#!/usr/bin/env python3
"""
Hidden-gem deal finder.

Scans a whole listings page — e.g. a hotukdeals category/tag page — and
flags any deal that matches your criteria: cheap enough outright,
discounted enough off its original price, or (once TEMPERATURE_RE
actually matches something live — see debug_temperature_markup and the
README's "2026-08-17" section, not the case as of that date) hot enough
with the hotukdeals community even with no known discount. Good for
"find me a laptop for my dad" style browsing rather than tracking one
specific item.

Works with any hotukdeals /tag/<category> or /search?q=<term> page, since
those all share the same URL and layout conventions. To watch something
other than laptops, just add another entry to watch_categories.json with a
different source_url (e.g. https://www.hotukdeals.com/tag/keyboards).

Run manually with:  python deal_finder.py
"""

import json
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import requests
from bs4 import BeautifulSoup

import email_templates
from notify import send_email
from retailer_price import get_retailer_price

CATEGORIES_FILE = "watch_categories.json"
STATE_FILE = "deal_state.json"
MAX_SEEN_PER_CATEGORY = 500  # cap so the state file doesn't grow forever

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-GB,en;q=0.9",
}

# Matches "£399", "£1,249.99", "£399.00" etc.
PRICE_RE = re.compile(r"£\s?(\d[\d,]*(?:\.\d{1,2})?)")
# Matches "was £499", "RRP £499", "was £499.99"
WAS_PRICE_RE = re.compile(r"(?:was|rrp|originally)\s*£\s?(\d[\d,]*(?:\.\d{1,2})?)", re.IGNORECASE)

# hotukdeals (and the wider Pepper network it's part of — mydealz, dealabs,
# pepper.com) score every deal by community "temperature": upvotes minus
# downvotes, shown next to the listing as e.g. "748°" (negative for
# poorly-received deals). It's the same signal a human would actually use
# when browsing — sort by hot, skim the top — so it works as a *second*,
# independent "is this genuinely good" check alongside price/discount rules,
# one that doesn't need a per-category price ceiling tuned in advance.
#
# Caveat, in the interest of not overstating confidence: this environment
# has no outbound access to hotukdeals.com (blocked by the sandbox's egress
# policy), so this regex could not be verified against a live page — it's
# built from the well-established "N°" convention used across the whole
# Pepper network, not confirmed against this session's actual markup. It's
# written to fail safe: if it doesn't match anything on a real page, no
# temperature is extracted, no gem gets flagged on this signal, and nothing
# else about the scanner is affected — the existing price/discount rules
# work exactly as before either way. Check the "temperature seen: ..." line
# in the very first live run's log after this ships to confirm it's
# actually matching; adjust the regex or DEFAULT_MIN_TEMPERATURE if not.
#
# The negative lookahead excludes "180°C"/"200°F" (oven/appliance
# temperatures, plausible in a Kitchenware listing's own title or
# description) from being misread as a community heat score — caught by a
# test case during development, not live data, so still worth a second look
# once real listings are flowing.
TEMPERATURE_RE = re.compile(r"(-?\d[\d,]*)\s?°(?![CcFf])")

# Deals in this range and above are the ones a human skimming "hot" on
# hotukdeals would actually stop and look at, based on general familiarity
# with the site's scale — not verified against live data from this session
# (see TEMPERATURE_RE above). Recalibrate from real observed values once
# there's a few days of run logs to look at: if "temperature seen" values
# cluster well below this, the site's scale runs cooler than assumed and
# this should come down; if every deal on the page clears it, raise it.
DEFAULT_MIN_TEMPERATURE = 500

# Each hotukdeals deal page embeds a hydration JSON blob with the retailer
# name and a cloaked outbound link — present in the raw HTML (no JS needed).
# The "Get deal" button itself has no static href; this is the only way to
# get the real retailer URL without a full browser.
MERCHANT_NAME_RE = re.compile(r'"merchantName":"([^"]*)"')
CLOAKED_LINK_RE = re.compile(r'"linkCloakedItemMainButton":"([^"]*)"')

# Caught live: "Nintendo Switch 2 Gaming Console... @ UK Tech Authorized
# Store" at £20 via AliExpress — a brand-new, hard-to-get console at a
# throwaway price from a marketplace with essentially no seller vetting is
# the textbook shape of a counterfeit/non-delivery listing, not a hidden
# gem. These marketplaces do carry some legitimate listings too, but the
# ratio of "genuinely good deal" to "scam or counterfeit risk" is bad
# enough — especially once loosened price/discount thresholds let almost
# anything "cheap" through — that dropping them outright fits the existing
# "err toward under-alerting rather than spamming/misleading" philosophy
# better than trying to tell good listings apart from bad ones on these
# specific sites. Matched against the resolved retailer_name, not the
# hotukdeals title, since that's the one thing here that's actually
# confirmed rather than community-typed.
LOW_TRUST_RETAILERS = ("aliexpress", "wish.com", "temu", "dhgate", "alibaba")


def load_json(path, default):
    if not os.path.exists(path):
        return default
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def save_json(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def to_float(price_str):
    try:
        return float(price_str.replace(",", ""))
    except (ValueError, AttributeError):
        return None


def find_deal_links(soup, base_url):
    """
    hotukdeals deal links all follow the pattern /deals/<slug>-<id>. Matching
    on the URL shape rather than a specific CSS class is more resilient to
    the site's markup changing.
    """
    seen_hrefs = set()
    links = []
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if "/deals/" not in href:
            continue
        if href in seen_hrefs:
            continue
        title = a.get_text(strip=True)
        if not title or len(title) < 8:
            # Skip icon-only / vote / comment links that happen to point at a deal.
            continue
        seen_hrefs.add(href)
        full_url = href if href.startswith("http") else requests.compat.urljoin(base_url, href)
        links.append({"title": title, "url": full_url, "anchor": a})
    return links


def _photo(image):
    """{"url", "width", "height"} for a JPEG of a deal's photo, or None."""
    if not image or not image.get("width") or not image.get("height"):
        return None
    name = image["name"]
    return {
        "url": f"https://images.hotukdeals.com/{image['path']}/{name}/re/768x768/qt/60/{name}.jpg",
        "width": image["width"],
        "height": image["height"],
    }


def extract_threads(soup):
    """Read deals from the JSON hotukdeals embeds for each card.

    Since late 2026 the listing HTML is only a loading skeleton with no
    /deals/ links at all; each card's real data sits in a data-vue3
    attribute as {"props": {"thread": {...}}}. That gives exact prices,
    community temperature and expiry instead of guesses from page text.
    Returns [] if the format isn't present, so callers can fall back to
    find_deal_links()."""
    deals = {}
    for el in soup.find_all(attrs={"data-vue3": True}):
        try:
            thread = json.loads(el["data-vue3"])["props"]["thread"]
            title, thread_id = thread["title"], str(thread["threadId"])
            slug = thread["titleSlug"]
        except (ValueError, KeyError, TypeError):
            continue
        if thread.get("type") not in (None, "Deal", "Voucher"):
            continue  # discussions, feedback threads etc.
        # 0 means "free" or "not given", neither of which is a price to compare.
        price = thread.get("price") or None
        original = thread.get("nextBestPrice") or None
        if price and original and original <= price:
            original = None
        deals[thread_id] = {
            "title": title,
            "url": f"https://www.hotukdeals.com/deals/{slug}-{thread_id}",
            "price": price,
            "original_price": original,
            "temperature": thread.get("temperature"),
            "expired": bool(thread.get("isExpired") or thread.get("isGone")),
            "merchant": (thread.get("merchant") or {}).get("merchantName"),
            "posted_at": thread.get("publishedAt"),
            # A hidden code is only revealed on the post itself, so say that one
            # is needed rather than print it.
            "voucher_code": None if thread.get("isVoucherCodeHidden") else thread.get("voucherCode") or None,
            "needs_code": bool(thread.get("voucherCode")),
            "ends_at": (thread.get("endDate") or {}).get("timestamp"),
            "delivery": (thread.get("shipping") or {}).get("price"),
            "photo": _photo(thread.get("mainImage")),
            "description": thread.get("listCardDescription") or "",
        }
    return list(deals.values())


# --- Laptop specs -----------------------------------------------------------
_GPU_RE = re.compile(r"\b(?:RTX|GTX|RX)\s?\d{3,4}\w*(?:\s?Ti)?(?:\s?\(?\d+\s?GB\)?)?", re.IGNORECASE)
_LABELLED_RAM_RE = re.compile(
    r"\b(\d{1,3})\s?GB\s?(?:of\s)?(?:(?:LP)?DDR\dX?|RAM|(?:unified\s)?memory)", re.IGNORECASE)
_SIZE_RE = re.compile(r"\b(\d{1,4})\s?(GB|TB)\b(\s?(?:SSD|eMMC|UFS|eUFS|NVMe|storage|HDD))?", re.IGNORECASE)
RAM_SIZES = (4, 8, 12, 16, 18, 24, 32, 36, 48, 64, 96, 128)

# Rough everyday-speed order, 0-100. Titles rarely carry enough to do better,
# and it only sorts deals; it never decides whether one is shown. First match
# wins, so put specific patterns first.
CPU_TIERS = [(re.compile(pattern, re.IGNORECASE), score) for pattern, score in (
    (r"\bM[3-9]\b(?=.*(?:Apple|MacBook))|(?:Apple|MacBook).*\bM[3-9]\b", 90),
    (r"(?:Apple|MacBook).*\bM[12]\b", 75),
    (r"Ryzen AI (?:9|7)|Ultra (?:X?[79])|Snapdragon X2|Core i9|\bi9-", 85),
    (r"Ryzen AI 5|Ultra 5|Snapdragon X", 72),
    (r"(?:Ryzen 7|R7)\D{0,8}[6-9]\d{3}|Core 7\b|i7-1[2-4]\d", 74),
    (r"(?:Ryzen 5|R5)\D{0,8}[6-9]\d{3}|Core 5\b|i5-1[2-4]\d", 64),
    (r"(?:Ryzen 7|R7)\D{0,8}5\d{3}|i7-11\d", 60),
    (r"(?:Ryzen 5|R5)\D{0,8}5\d{3}|i5-11\d", 52),
    (r"Ryzen 7|\bi7\b", 48),
    (r"Ryzen 5|\bi5\b", 42),
    (r"Core 3\b|\bi3\b|Ryzen 3", 30),
    (r"Celeron|Pentium|\bN\d{2,3}\b|Athlon|MediaTek|Kompanio", 10),
)]


def parse_laptop_specs(text):
    """Best-effort {"ram_gb", "storage_gb", "cpu_score"}; None where unknown."""
    text = _GPU_RE.sub(" ", text)
    ram = None
    labelled = _LABELLED_RAM_RE.search(text)
    if labelled:
        ram = int(labelled.group(1))
    storage = []
    for match in _SIZE_RE.finditer(text):
        size = int(match.group(1)) * (1024 if match.group(2).upper() == "TB" else 1)
        if match.group(3) or size > 128:
            storage.append(size)
        elif ram is None and size in RAM_SIZES:
            ram = size
        elif size == 128:
            storage.append(size)
    cpu = next((score for pattern, score in CPU_TIERS if pattern.search(text)), None)
    return {"ram_gb": ram, "storage_gb": max(storage) if storage else None, "cpu_score": cpu}


def deal_specs(deal):
    """Specs from the title, with gaps filled in from the description."""
    specs = parse_laptop_specs(deal["title"])
    if specs["ram_gb"] is None or specs["storage_gb"] is None:
        extra = parse_laptop_specs(deal.get("description", ""))
        specs = {k: v if v is not None else extra[k] for k, v in specs.items()}
    return specs


def specs_summary(specs):
    parts = []
    if specs["ram_gb"]:
        parts.append(f"{specs['ram_gb']}GB RAM")
    if specs["storage_gb"]:
        size = specs["storage_gb"]
        parts.append(f"{size // 1024}TB storage" if size >= 1024 else f"{size}GB storage")
    if specs["cpu_score"] is not None:
        parts.append(f"CPU {specs['cpu_score']}/100")
    return ", ".join(parts)


def laptop_rank(specs):
    """CPU first, then storage: each doubling above 256GB is worth 8 CPU points."""
    storage_steps = {512: 8, 1024: 16, 2048: 24}
    size = specs["storage_gb"] or 0
    bonus = max((points for step, points in storage_steps.items() if size >= step), default=0)
    return (specs["cpu_score"] or 0) + bonus


def nearby_text(anchor_tag):
    """Grab text from the link's container (title + description + price) so
    we can find price mentions that live outside the <a> tag itself.

    Checks the anchor's own text first, before climbing to any ancestor: the
    one piece of text that can never contain another listing's content, so
    a price found there needs no further checking. Only when the anchor's
    own text has no price does this climb — up to 4 ancestor levels (going
    further starts pulling in the shared list container that wraps every
    deal on the page) — preferring the first container with a £ price over
    one that's merely long enough (see the 2026-08 note below for why).

    2026-08-17: a container is only trusted -- for either its price or as
    the length-based fallback -- if it doesn't also contain a link to a
    *different* deal. Added after a real case: "Apple AirPods Pro 3
    Wireless Earbuds" (no price anywhere in its own title) got flagged as a
    "gem" at a nonsensical £3.00, because its immediate container also held
    a neighbouring listing's link and price with nothing to separate them.
    Checking the anchor's own text first (above) closes part of this gap,
    but only when the price genuinely is in the title -- it does nothing
    when the title itself has no price and the climb is unavoidable, which
    is exactly what happened here. Comparing hrefs (not just counting
    anchors) specifically so a container holding two links to the *same*
    deal -- a title link plus a thumbnail or comment-count link, for
    instance -- still counts as single-listing and isn't penalised.

    Originally (pre-2026-08-17): real listings confirmed live on hotukdeals
    routinely have titles alone over 40 characters, which used to make the
    old length-only fallback check return right at the title -- before ever
    reaching the price, which typically sits one level further out.
    Measured against 40 real live listings across two category pages: the
    old length-only check missed the price on ~90% of them; fixed by
    preferring the first ancestor containing "£" over merely being long."""
    own_text = anchor_tag.get_text(" ", strip=True)
    if "£" in own_text:
        return own_text

    own_href = anchor_tag.get("href", "")
    container = anchor_tag
    fallback = None
    for _ in range(4):
        if container.parent is None:
            break
        container = container.parent

        other_deal_links = any(
            "/deals/" in a["href"] and a["href"] != own_href
            for a in container.find_all("a", href=True)
        )
        if other_deal_links:
            # This container's text could belong to a different listing --
            # never trust it, as a price match or as the length fallback.
            continue

        text = container.get_text(" ", strip=True)
        if "£" in text:
            return text
        if len(text) > 40 and fallback is None:
            fallback = text
    return fallback or own_text


def extract_prices(text):
    """Returns (current_price, original_price_or_None)."""
    was_match = WAS_PRICE_RE.search(text)
    original = to_float(was_match.group(1)) if was_match else None

    all_prices = [to_float(m.group(1)) for m in PRICE_RE.finditer(text)]
    all_prices = [p for p in all_prices if p is not None]
    if not all_prices:
        return None, original

    if original is not None and original in all_prices:
        others = [p for p in all_prices if p != original]
        current = min(others) if others else min(all_prices)
    else:
        current = min(all_prices)

    return current, original


def matches_keywords(title, include_keywords, exclude_keywords):
    title_l = title.lower()
    if exclude_keywords and any(k.lower() in title_l for k in exclude_keywords):
        return False
    if include_keywords and not any(k.lower() in title_l for k in include_keywords):
        return False
    return True


def pick_item(deal, keywords):
    """For a post listing several products, the part about the one we want.

    hotukdeals files "Samsung Galaxy Z Fold6 / iPhone SE 5G £79" as a £479
    Samsung, so a search for the iPhone would call it over budget. If only a
    later part of the title matches, return the deal as that part, with its own
    price. The photo and shop link belong to the main product, so they're
    dropped and it links to the post."""
    parts = [part.strip() for part in re.split(r"\s[/|]+\s", deal["title"])]
    if not keywords or matches_keywords(parts[0], keywords, []):
        return deal
    for part in parts[1:]:
        price = PRICE_RE.search(part)
        if price and matches_keywords(part, keywords, []):
            name = (part[:price.start()].rstrip() + " " + part[price.end():].lstrip()).strip()
            return {**deal, "title": name, "price": to_float(price.group(1)), "original_price": None,
                    "photo": None, "one_of_several": True}
    return deal


def extract_temperature(text):
    """Returns the deal's community "temperature" (hotukdeals' upvotes-minus-
    downvotes heat score) as an int, or None if no "N°" pattern is found in
    the listing's nearby text. See TEMPERATURE_RE above for the caveat on
    this not being verified against a live page. Takes the first match —
    same container text used for price parsing, and in practice there's only
    one temperature figure per listing."""
    match = TEMPERATURE_RE.search(text)
    if not match:
        return None
    return to_float(match.group(1))


def evaluate_deal(title, current_price, original_price, temperature, category):
    reasons = []
    # Hard limits: no discount or community heat can override these.
    if category.get("strict_budget") and (current_price is None or current_price > category["max_price"]):
        return []
    if current_price is not None and current_price < category.get("min_price", 0):
        return []  # an accessory, not the thing itself

    if current_price is not None and current_price <= category["max_price"]:
        reasons.append(f"cheap: {category['currency']}{current_price:.2f} <= threshold {category['currency']}{category['max_price']:.2f}")

    if original_price and current_price:
        discount_pct = round((1 - current_price / original_price) * 100)
        if discount_pct >= category.get("min_discount_percent", 101):
            reasons.append(f"{discount_pct}% off (was {category['currency']}{original_price:.2f})")

    # Opt-out rather than opt-in: defaults on for every category (including
    # ones added later) at DEFAULT_MIN_TEMPERATURE, since a genuinely
    # community-hot deal is worth surfacing regardless of whether that
    # category's price/discount rules happen to catch it too. Set
    # "min_temperature" to a specific value to tune per category, or to a
    # number above any real temperature (e.g. 999999) to disable it for one.
    if temperature is not None and temperature >= category.get("min_temperature", DEFAULT_MIN_TEMPERATURE):
        reasons.append(f"{temperature:g}° hot deal (community-voted)")

    return reasons


def is_low_trust_retailer(retailer_name, retailer_url):
    """Checks both the resolved merchant name and the resolved URL's host,
    since either one might be the only signal available (merchantName can
    be missing from hotukdeals' hydration JSON even when the redirect
    itself resolved fine)."""
    haystack = f"{retailer_name or ''} {retailer_url or ''}".lower()
    return any(retailer in haystack for retailer in LOW_TRUST_RETAILERS)


def resolve_retailer_link(deal_url):
    """Visit the hotukdeals deal page and follow its cloaked outbound link to
    the real retailer product page. Returns (retailer_url, retailer_name) —
    either can be None if that part couldn't be resolved; callers should fall
    back to the hotukdeals deal_url itself when retailer_url is None."""
    try:
        resp = requests.get(deal_url, headers=HEADERS, timeout=20)
        resp.raise_for_status()
    except requests.RequestException as e:
        print(f"  [!] Couldn't fetch deal page for retailer link: {e}")
        return None, None

    merchant_match = MERCHANT_NAME_RE.search(resp.text)
    retailer_name = merchant_match.group(1) if merchant_match else None

    cloaked_match = CLOAKED_LINK_RE.search(resp.text)
    if not cloaked_match:
        return None, retailer_name
    cloaked_url = cloaked_match.group(1).replace("\\/", "/")

    try:
        redirect_resp = requests.get(cloaked_url, headers=HEADERS, timeout=15, allow_redirects=True)
    except requests.Timeout as e:
        # Some shops are too slow to answer a script (John Lewis usually is),
        # but by now we know the address, and it opens fine in a browser.
        slow_url = e.request.url if e.request is not None else ""
        if not slow_url or "hotukdeals.com" in slow_url:
            print(f"  [!] Couldn't follow retailer redirect: {e}")
            return None, retailer_name
        return slow_url, retailer_name
    except requests.RequestException as e:
        print(f"  [!] Couldn't follow retailer redirect: {e}")
        return None, retailer_name

    # Caught live: a gem's retailer link resolved cleanly to
    # uswitch.com/404 — the redirect itself succeeded (no exception), it
    # just landed on a dead page, and that got presented as a normal "View
    # deal" link. A broken destination is worse than no destination (it's
    # a link the reader will actually click), so reject any non-2xx final
    # page the same way a failed redirect already is, falling back to the
    # hotukdeals thread instead.
    #
    # Only 404/410/5xx count as dead, though: Currys, AO and others answer
    # scripts with 403/429 on pages that open fine in a normal browser.
    if not redirect_resp.ok and redirect_resp.status_code not in (401, 403, 429):
        print(f"  [!] Retailer redirect landed on a {redirect_resp.status_code} page: {redirect_resp.url[:80]}")
        return None, retailer_name

    retailer_url = redirect_resp.url

    return retailer_url, retailer_name


def live_matches(deals, category, lowest, highest):
    """Live deals that fit a search in every way, priced from lowest to highest,
    best first: by laptop specs if the search has them, otherwise cheapest."""
    fits = [
        deal for deal in deals
        if deal.get("price") and lowest <= deal["price"] <= highest
        and not deal.get("expired")
        and matches_keywords(deal["title"], category.get("include_keywords", []), category.get("exclude_keywords", []))
        and not is_low_trust_retailer(deal.get("merchant"), None)
        and (not category.get("laptop_specs") or (deal_specs(deal)["ram_gb"] or 0) >= category.get("min_ram_gb", 0))
    ]
    if category.get("laptop_specs"):
        return sorted(fits, key=lambda d: (-laptop_rank(deal_specs(d)), d["price"]))
    return sorted(fits, key=lambda d: d["price"])


def nothing_new_for(deals, category, sent):
    """What to say about a pinned search with no new match: the best one already
    sent that's still live, or else the cheapest that's up to 25% over budget.
    Returns {"still_live": entry or None, "closest": entry or None}."""
    def entry(found):
        return build_gem_entry(category, found, found["price"], found["original_price"], found["temperature"], [],
                               retailer_name=found.get("merchant")) if found else None

    limit = category["max_price"]
    still_live = [d for d in live_matches(deals, category, category.get("min_price", 0), limit) if d["url"] in sent]
    if still_live:
        return {"still_live": entry(still_live[0]), "closest": None}
    over = live_matches(deals, category, limit + 0.01, limit * 1.25)
    return {"still_live": None, "closest": entry(min(over, key=lambda d: d["price"], default=None))}


def build_gem_entry(category, deal, current_price, original_price, temperature, reasons,
                    retailer_url=None, retailer_name=None, shop_price=None, rank=None):
    """Everything the emails need to know about one deal."""
    discount_pct = None
    if current_price is not None and original_price and original_price > current_price:
        discount_pct = round((1 - current_price / original_price) * 100)
    return {
        "category": category["name"],
        "currency": category["currency"],
        "title": deal["title"],
        "url": deal["url"],
        "price": current_price,
        "original_price": original_price if discount_pct is not None else None,
        "discount_pct": discount_pct,
        "temperature": temperature,
        "reasons": reasons,
        # Link to the real retailer page when we managed to resolve one;
        # otherwise fall back to the hotukdeals thread itself.
        "link_url": retailer_url or deal["url"],
        "retailer_name": retailer_name,
        "retailer_resolved": retailer_url is not None,
        # None whenever the retailer's live price couldn't be fetched or
        # extracted — never treated as a discrepancy, just "unverified".
        "shop_price": shop_price,
        "rank": rank,  # only set for categories with laptop_specs on
        "posted_at": deal.get("posted_at"),
        "voucher_code": deal.get("voucher_code"),
        "needs_code": deal.get("needs_code", False),
        "ends_at": deal.get("ends_at"),
        "delivery": deal.get("delivery"),
        "photo": deal.get("photo"),
        "one_of_several": deal.get("one_of_several", False),
    }


# If a category's raw scan (before any keyword/price filtering) finds fewer
# links than this despite a successful fetch, the page structure probably
# changed underneath the scraper. All current categories normally return
# 10+ links, so this floor has real margin without being trigger-happy on a
# genuinely quiet day (quiet days mean zero *gems*, not zero *listings* —
# hotukdeals' tag pages are always active).
LISTING_COUNT_FLOOR = 3


def debug_temperature_markup(raw_html, max_snippets=5):
    """Opt-in diagnostic (DEBUG_TEMPERATURE=1 env var, or the workflow's
    "Run workflow" button with the debug_temperature checkbox) for when
    TEMPERATURE_RE isn't matching on a real page — as confirmed happening
    on the first live run after this feature shipped, from an environment
    with no way to inspect hotukdeals' actual markup directly. Prints raw
    context around every literal "°" in the page's full HTML (not just
    near a deal link, and before any BeautifulSoup text-extraction that
    might already be losing the structure that matters), so the real
    pattern can be read directly from the Actions log instead of guessed
    again. Deliberately not wired into a normal run's logic — this only
    ever prints, never changes what gets scanned or flagged."""
    if not os.environ.get("DEBUG_TEMPERATURE"):
        return
    indices = [i for i, ch in enumerate(raw_html) if ch == "°"]
    print(f"  [debug] Raw HTML contains {len(indices)} '°' character(s).")
    for i in indices[:max_snippets]:
        start, end = max(0, i - 60), min(len(raw_html), i + 20)
        snippet = raw_html[start:end].replace("\n", "\\n")
        print(f"  [debug]   ...{snippet}...")
    if not indices:
        print("  [debug] No '°' anywhere in the raw HTML — the temperature "
              "score likely isn't in the server-rendered page at all (e.g. "
              "loaded client-side), not just formatted differently than "
              "TEMPERATURE_RE expects.")


# Retailer price verification is a real headless-browser launch per gem
# (~5-20s each), which is fine at the volume this was built for — a
# handful of gems a week. It stops being fine once volume is the explicit
# goal: a single catch-up run across newly-added/loosened categories found
# 38 gems and took 4+ minutes, almost entirely on sequential per-gem
# browser launches. This caps it so a big run (or a miscalibrated
# threshold letting through far more than expected) can't turn into an
# unbounded run — gems beyond the cap still get found and emailed with
# their price/discount/temperature reasons intact, they just skip the
# extra retailer-price check, same as when Playwright itself is
# unavailable. Budget is shared across all categories in a run, not
# per-category, since categories are processed in sequence within the
# same run's time budget.
MAX_RETAILER_PRICE_CHECKS_PER_RUN = 20

# Best deals kept per category per run (override with "max_gems"). With exact
# prices on every listing, far more deals qualify than anyone would read: the
# first live test found 178. The rest are marked seen, not queued for later.
MAX_GEMS_PER_CATEGORY = 6


def process_category(category, state, all_gems, retailer_price_budget):
    name = category["name"]
    source_url = category["source_url"]
    source_urls = [source_url] + category.get("extra_source_urls", [])
    print(f"Scanning: {name} ({', '.join(source_urls)})")
    cat_state = state.setdefault(name, {})
    # Most categories remember every deal they've looked at. A pinned search
    # only remembers what it has sent, so a deal that was over budget is found
    # if its price drops.
    pinned = category.get("pinned", False)
    memory = "sent_urls" if pinned else "seen_urls"
    # Kept as an ordered list (oldest-seen first), not just a set: the old
    # code tracked `seen` purely as a set and trimmed with `list(seen)[-N:]`,
    # but Python set iteration order isn't insertion order — that trim was
    # evicting an effectively arbitrary 500, not the oldest 500, so a URL
    # seen seconds ago could get dropped while one from months back stayed.
    # Harmless while every category is well under the 500 cap (as they all
    # are today), but a real latent bug now that scan frequency and category
    # count are both going up. `seen_order` is the source of truth for what
    # gets kept; `seen` alongside it is just an O(1) membership check.
    seen_order = list(cat_state.get(memory, []))
    seen = set(seen_order)
    seen_before = frozenset(seen)

    deals, errors = {}, []
    for page_url in source_urls:
        try:
            resp = requests.get(page_url, headers=HEADERS, timeout=20)
            resp.raise_for_status()
        except requests.RequestException as e:
            print(f"  [!] Failed to fetch listing page: {e}")
            errors.append(str(e))
            continue
        debug_temperature_markup(resp.text)
        soup = BeautifulSoup(resp.text, "html.parser")
        for deal in extract_threads(soup) or find_deal_links(soup, page_url):
            deals.setdefault(deal["url"], deal)
    if errors:
        # Any failed page is reported, but only after using the ones that worked.
        print(f"  [!] {len(errors)} of {len(source_urls)} page(s) failed.")
    summary = {
        "name": name, "source_url": source_url, "currency": category["currency"],
        "pinned": pinned, "max_price": category["max_price"],
        "min_ram_gb": category.get("min_ram_gb"), "closest": None, "still_live": None,
    }
    if len(errors) == len(source_urls):
        return {**summary, "fetch_ok": False, "listings_found": 0, "detail": "; ".join(errors)}
    deal_links = [pick_item(deal, category.get("include_keywords")) for deal in deals.values()]
    print(f"  Found {len(deal_links)} deals.")

    temperatures_seen = []
    new_gems = 0
    candidates = []
    for deal in deal_links:
        if deal["url"] in seen or deal.get("expired"):
            continue

        if not matches_keywords(deal["title"], category.get("include_keywords", []),
                                 category.get("exclude_keywords", [])):
            continue

        try:
            if "anchor" in deal:  # old-style page: guess from surrounding text
                text = nearby_text(deal["anchor"])
                current_price, original_price = extract_prices(text)
                temperature = extract_temperature(text)
            else:
                current_price, original_price = deal["price"], deal["original_price"]
                temperature = deal["temperature"]
                if temperature is not None:
                    temperature = round(temperature)
            if temperature is not None:
                temperatures_seen.append(temperature)
            reasons = evaluate_deal(deal["title"], current_price, original_price, temperature, category)
            rank = None
            if reasons and category.get("laptop_specs"):
                specs = deal_specs(deal)
                if (specs["ram_gb"] or 0) < category.get("min_ram_gb", 0):
                    reasons = []
                else:
                    rank = laptop_rank(specs)
                    reasons.insert(0, specs_summary(specs))
        except Exception as e:
            # One malformed listing shouldn't take down the whole run — skip it,
            # leave it unmarked in `seen` so it gets another chance next time.
            print(f"  [!] Skipping unparseable deal: {deal['title'][:60]} ({e})")
            continue

        # Mark as seen either way, so we don't re-check non-matches forever.
        if deal["url"] not in seen and (reasons or not pinned):
            seen.add(deal["url"])
            seen_order.append(deal["url"])

        if reasons:
            candidates.append((deal, current_price, original_price, temperature, reasons, rank))

    # Best first: laptop specs where scored, then community heat.
    candidates.sort(key=lambda c: (-(c[5] or 0), -(c[3] or 0)))
    max_gems = category.get("max_gems", MAX_GEMS_PER_CATEGORY)
    if len(candidates) > max_gems:
        print(f"  {len(candidates)} deals qualified, keeping the best {max_gems}.")
    for deal, current_price, original_price, temperature, reasons, rank in candidates[:max_gems]:
        print(f"  [+] Gem: {deal['title'][:70]} -> {reasons}")
        if deal.get("one_of_several"):
            retailer_url, retailer_name = None, None  # the post's link is for its main product
        else:
            retailer_url, retailer_name = resolve_retailer_link(deal["url"])
        retailer_name = retailer_name or deal.get("merchant")
        if retailer_url:
            print(f"      -> retailer link resolved: {retailer_name or '?'} ({retailer_url[:80]})")
        else:
            print(f"      -> couldn't resolve a retailer link, linking to hotukdeals instead")

        if is_low_trust_retailer(retailer_name, retailer_url):
            print(f"      -> dropping: low-trust marketplace ({retailer_name or retailer_url})")
            continue

        shop_price = None
        if retailer_url and retailer_price_budget["remaining"] <= 0:
            print(f"      -> skipping retailer price check, run budget "
                  f"({MAX_RETAILER_PRICE_CHECKS_PER_RUN}) already used up this run")
        elif retailer_url:
            # Only ever attempted for gems that already qualified — this
            # is deliberately not a bulk-scraping feature. A failure
            # here (missing Playwright install, browser/network error,
            # nothing extractable from the page) leaves shop_price as None
            # and never affects whether the gem gets flagged or emailed.
            retailer_price_budget["remaining"] -= 1
            try:
                shop_price, price_source = get_retailer_price(retailer_url)
            except Exception as e:
                print(f"      -> retailer price check crashed ({type(e).__name__}: {e}), skipping")
            if shop_price is not None:
                print(f"      -> retailer's live price ({price_source}): {category['currency']}{shop_price:.2f}")
            else:
                print(f"      -> couldn't verify retailer's live price")

        all_gems.append(build_gem_entry(
            category, deal, current_price, original_price, temperature, reasons,
            retailer_url=retailer_url, retailer_name=retailer_name,
            shop_price=shop_price, rank=rank,
        ))
        new_gems += 1

    # Observability for TEMPERATURE_RE's live accuracy (see its comment above)
    # — the first thing to check in the run log if hot-deal gems never show up.
    if temperatures_seen:
        print(f"  Temperature seen on {len(temperatures_seen)} listing(s): "
              f"{min(temperatures_seen):g}° to {max(temperatures_seen):g}°")
    else:
        print("  No temperature (\"N°\") pattern matched on this page.")

    # Trim state so it doesn't grow forever, keeping the most-recently-seen
    # MAX_SEEN_PER_CATEGORY URLs now that seen_order is actually ordered.
    cat_state[memory] = seen_order[-MAX_SEEN_PER_CATEGORY:]
    if pinned:
        cat_state.pop("seen_urls", None)  # from before pinned searches had their own memory
    cat_state["last_checked"] = datetime.now(timezone.utc).isoformat()
    if new_gems == 0:
        print("  No new gems this run.")

    if pinned and new_gems == 0:
        summary.update(nothing_new_for(deal_links, category, seen_before))
    return {**summary, "fetch_ok": True, "listings_found": len(deal_links),
            "detail": "; ".join(errors) or None}


def fetch_photos(gems):
    """Download the deals' photos as {url: jpeg_bytes}, skipping any that fail.
    They're sent inside the email rather than linked to: see email_templates."""
    def fetch(url):
        try:
            resp = requests.get(url, headers=HEADERS, timeout=10)
            resp.raise_for_status()
        except requests.RequestException:
            return None
        # These run to about 30KB each. Anything huge is not what was asked for.
        return resp.content if resp.content[:2] == b"\xff\xd8" and len(resp.content) < 400_000 else None

    urls = list({g["photo"]["url"] for g in gems if g["photo"]})
    with ThreadPoolExecutor(max_workers=6) as pool:
        photos = {url: data for url, data in zip(urls, pool.map(fetch, urls)) if data}
    print(f"  {len(photos)} of {len(urls)} deal photos downloaded.")
    return photos


def _send(message):
    return send_email(message.subject, message.text, html_body=message.html, images=message.images)


def send_digest_email(all_gems, health):
    """One email covering every new gem found this run, grouped by category."""
    return _send(email_templates.digest(all_gems, health, fetch_photos(all_gems + _also_shown(health))))


def send_alert_email(matches, health):
    """Sent between digests, as soon as a pinned search finds something."""
    return _send(email_templates.alert(matches, health, fetch_photos(matches)))


def _also_shown(health):
    """The already-sent or near-miss deals shown for searches with no new match."""
    return [deal for h in health for deal in (h["still_live"], h["closest"]) if deal]


def _health_problems(health):
    return [
        h for h in health
        if h is not None and (not h["fetch_ok"] or h["listings_found"] < LISTING_COUNT_FLOOR)
    ]


def send_status_ping(health):
    """Fires only on runs where the digest didn't — i.e. nothing new was
    found — and only when nothing's actually broken (a broken run gets the
    health-check email instead, which already covers this ground with the
    real diagnostic; sending both would be redundant and part of this one
    would be misleadingly upbeat). Without this at all, a genuinely quiet
    morning and a silently broken scraper looked the same from the inbox:
    no email either way. This makes "ran fine, nothing new" visible too, so
    silence never has to be interpreted rather than confirmed."""
    if _health_problems(health):
        print("Skipping status ping — health check email covers this run instead.")
        return

    _send(email_templates.nothing_new(health, fetch_photos(_also_shown(health))))


# Below this many gems, a 0% retailer-link resolution rate is equally well
# explained by one or two individually-awkward listings (e.g. a merchant
# hotukdeals doesn't cloak, or a redirect that timed out) as by an actual
# break — not worth a warning until there's enough volume to rule that out.
RETAILER_LINK_FLOOR_SAMPLE = 3


def _retailer_link_problem(all_gems):
    """resolve_retailer_link() is a second, independent fetch path — a request
    for the deal's own hotukdeals page, then a redirect follow — with its own
    way to silently break (hotukdeals renaming the hydration JSON keys it
    regexes for, or blocking that specific request pattern) that the
    listings-found signal in _health_problems can't see at all: a broken
    resolver doesn't stop any gems being found, it just quietly degrades
    every link back to the hotukdeals thread instead of the retailer page.
    Only flags a full stop (zero successes) with enough gems this run to
    rule out ordinary per-listing resolution misses."""
    if len(all_gems) < RETAILER_LINK_FLOOR_SAMPLE:
        return None
    if any(g["retailer_resolved"] for g in all_gems):
        return None
    return (
        f"none of the {len(all_gems)} deals could be linked to the shop's own page, so "
        f"links go to hotukdeals instead. It may have changed the JSON that "
        f"resolve_retailer_link() reads (merchantName, linkCloakedItemMainButton)."
    )


def check_scanner_health(health, all_gems):
    """A quiet week (zero *gems*) and a broken scraper (zero *listings* found
    at all) look identical from the digest alone — this is the difference.
    Sent as a separate, distinctly-subjected email from the regular digest,
    so it's never missed or confused with "nothing new today"."""
    problems = _health_problems(health)
    retailer_problem = _retailer_link_problem(all_gems)
    if not problems and not retailer_problem:
        return

    lines = []
    for h in problems:
        if not h["fetch_ok"]:
            lines.append((h["name"], f"the page didn't load. {h['detail']}"))
        else:
            lines.append((h["name"], f"only {h['listings_found']} deals on the page, normally 10 or more."))
    if retailer_problem:
        lines.append(("Shop links", retailer_problem))
    print(f"::warning::Scanner health check failed for: {', '.join(name for name, _ in lines)}")
    _send(email_templates.problem(lines))


def last_digest(state):
    """When the last digest went out, or None if there hasn't been one. Until
    that's been recorded once, go by the last time anything was checked, because
    every run used to send one."""
    recorded = state.get("_digest", {}).get("last_sent")
    times = [recorded] if recorded else [c["last_checked"] for c in state.values() if c.get("last_checked")]
    return max(map(datetime.fromisoformat, times), default=None)


def hours_since_digest(state, now=None):
    previous = last_digest(state)
    return None if previous is None else ((now or datetime.now(timezone.utc)) - previous).total_seconds() / 3600


def digest_due(state, morning, now=None):
    """Whether this scheduled run should send the digest.

    It's meant for the morning run, every EMAIL_EVERY_DAYS. That's measured from
    the last digest rather than by date, because GitHub starts runs hours late
    and sometimes misses one. The 12 hours' slack sits midway between two
    mornings, so a late start never tips it the wrong way. If the right morning
    is missed altogether, the next run of any kind sends it 12 hours later."""
    waited = hours_since_digest(state, now)
    slack = -12 if morning else 12
    return waited is None or waited >= email_templates.EMAIL_EVERY_DAYS * 24 + slack


def check_pinned_searches(categories, state):
    """Between digests, look at the pinned searches only, and send an email only
    if one of them has a new match. Trouble loading a page is left for the
    digest to report: this will be back in a few hours anyway."""
    # Write this down first, or checking these would put off the next digest.
    state["_digest"] = {"last_sent": last_digest(state).isoformat()}
    pinned = [c for c in categories if c.get("pinned")]
    matches = []
    budget = {"remaining": MAX_RETAILER_PRICE_CHECKS_PER_RUN}
    health = [process_category(category, state, matches, budget) for category in pinned]
    if matches and not send_alert_email(matches, health):
        print("::error::Alert not sent, so these deals will be retried next run.")
        return 1
    save_json(STATE_FILE, state)
    print(f"::notice::{len(matches) or 'No'} new for {', '.join(c['name'] for c in pinned) or 'any pinned search'}. "
          f"The last full email was {hours_since_digest(state):.0f} hours ago.")


def main():
    categories = load_json(CATEGORIES_FILE, [])
    state = load_json(STATE_FILE, {})

    if not categories:
        print("No categories configured in watch_categories.json — nothing to do.")
        return

    # Runs started by hand always send the full email.
    scheduled = os.environ.get("GITHUB_EVENT_NAME") == "schedule"
    if scheduled and not digest_due(state, morning=bool(os.environ.get("MORNING_RUN"))):
        return check_pinned_searches(categories, state)

    all_gems = []
    retailer_price_budget = {"remaining": MAX_RETAILER_PRICE_CHECKS_PER_RUN}
    previous = last_digest(state)
    health = [process_category(category, state, all_gems, retailer_price_budget) for category in categories]

    # Only remember deals once the email about them has gone out. Saving first
    # meant a failed send lost those deals for good.
    if all_gems and not send_digest_email(all_gems, health):
        print("::error::Digest not sent, so these deals will be retried next run.")
        return 1
    # If nothing loaded at all, this one doesn't count and the next run tries again.
    sent = datetime.now(timezone.utc) if any(h["fetch_ok"] for h in health) else previous
    if sent:
        state["_digest"] = {"last_sent": sent.isoformat()}
    save_json(STATE_FILE, state)

    if not all_gems:
        print("No new gems across any category this run.")
        send_status_ping(health)

    check_scanner_health(health, all_gems)

    print("Done.")


if __name__ == "__main__":
    sys.exit(main())
