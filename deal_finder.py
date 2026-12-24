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

import html
import json
import os
import re
import sys
from datetime import datetime, timezone

import requests
from bs4 import BeautifulSoup

from notify import send_email
from retailer_price import compare_to_retailer_price, get_retailer_price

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


def build_gem_entry(category_name, title, url, current_price, original_price, temperature, reasons,
                     currency, retailer_url=None, retailer_name=None, retailer_price_note=None, rank=None):
    price_str = f"{currency}{current_price:.2f}" if current_price is not None else "price unclear"
    discount_pct = None
    original_price_str = None
    savings_str = None
    if current_price is not None and original_price and original_price > current_price:
        discount_pct = round((1 - current_price / original_price) * 100)
        original_price_str = f"{currency}{original_price:.2f}"
        savings_str = f"{currency}{original_price - current_price:.2f}"
    return {
        "category": category_name,
        "title": title,
        "url": url,
        "price_str": price_str,
        "original_price_str": original_price_str,
        "discount_pct": discount_pct,
        "savings_str": savings_str,
        "temperature": temperature,
        "reasons": reasons,
        # Link to the real retailer page when we managed to resolve one;
        # otherwise fall back to the hotukdeals thread itself.
        "link_url": retailer_url or url,
        "retailer_name": retailer_name,
        "retailer_resolved": retailer_url is not None,
        # None whenever the retailer's live price couldn't be fetched or
        # extracted — never treated as a discrepancy, just "unverified".
        "retailer_price_note": retailer_price_note,
        "rank": rank,  # only set for categories with laptop_specs on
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
    cat_state = state.setdefault(name, {"seen_urls": []})
    # Kept as an ordered list (oldest-seen first), not just a set: the old
    # code tracked `seen` purely as a set and trimmed with `list(seen)[-N:]`,
    # but Python set iteration order isn't insertion order — that trim was
    # evicting an effectively arbitrary 500, not the oldest 500, so a URL
    # seen seconds ago could get dropped while one from months back stayed.
    # Harmless while every category is well under the 500 cap (as they all
    # are today), but a real latent bug now that scan frequency and category
    # count are both going up. `seen_order` is the source of truth for what
    # gets kept; `seen` alongside it is just an O(1) membership check.
    seen_order = list(cat_state["seen_urls"])
    seen = set(seen_order)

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
    if len(errors) == len(source_urls):
        return {"name": name, "source_url": source_url, "fetch_ok": False,
                "listings_found": 0, "detail": "; ".join(errors)}
    deal_links = list(deals.values())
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
                specs = parse_laptop_specs(deal["title"])
                if specs["ram_gb"] is None or specs["storage_gb"] is None:
                    extra = parse_laptop_specs(deal.get("description", ""))
                    specs = {k: v if v is not None else extra[k] for k, v in specs.items()}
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
        if deal["url"] not in seen:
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
        retailer_url, retailer_name = resolve_retailer_link(deal["url"])
        if retailer_url:
            print(f"      -> retailer link resolved: {retailer_name or '?'} ({retailer_url[:80]})")
        else:
            print(f"      -> couldn't resolve a retailer link, linking to hotukdeals instead")

        if is_low_trust_retailer(retailer_name, retailer_url):
            print(f"      -> dropping: low-trust marketplace ({retailer_name or retailer_url})")
            continue

        retailer_price_note = None
        if retailer_url and retailer_price_budget["remaining"] <= 0:
            print(f"      -> skipping retailer price check, run budget "
                  f"({MAX_RETAILER_PRICE_CHECKS_PER_RUN}) already used up this run")
        elif retailer_url:
            # Only ever attempted for gems that already qualified — this
            # is deliberately not a bulk-scraping feature. A failure
            # here (missing Playwright install, browser/network error,
            # nothing extractable from the page) degrades to "no note"
            # and never affects whether the gem gets flagged or emailed.
            retailer_price_budget["remaining"] -= 1
            try:
                retailer_price, price_source = get_retailer_price(retailer_url)
            except Exception as e:
                print(f"      -> retailer price check crashed ({type(e).__name__}: {e}), skipping")
                retailer_price, price_source = None, None
            if retailer_price is not None:
                print(f"      -> retailer's live price ({price_source}): {category['currency']}{retailer_price:.2f}")
                retailer_price_note = compare_to_retailer_price(current_price, retailer_price)
            else:
                print(f"      -> couldn't verify retailer's live price")

        all_gems.append(build_gem_entry(
            name, deal["title"], deal["url"], current_price, original_price, temperature, reasons,
            category["currency"], retailer_url=retailer_url, retailer_name=retailer_name,
            retailer_price_note=retailer_price_note, rank=rank,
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
    cat_state["seen_urls"] = seen_order[-MAX_SEEN_PER_CATEGORY:]
    cat_state["last_checked"] = datetime.now(timezone.utc).isoformat()
    if new_gems == 0:
        print("  No new gems this run.")

    return {"name": name, "source_url": source_url, "fetch_ok": True,
            "listings_found": len(deal_links), "detail": "; ".join(errors) or None}


# No externally-loaded webfont: an HTML email fetching a remote resource
# (Google Fonts, tracking pixels, anything) is a well-known spam signal, and
# it's what got the redesigned digest flagged as spam on its first real send
# (the old plain-text version, with no external resources, always landed in
# the inbox). This stack uses each platform's native UI font instead — San
# Francisco on Apple, Segoe UI on Windows — which still reads as deliberate
# and modern without any external request.
FONT_STACK = "-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif"

# Dark theme — a deliberate single-theme design, not a light theme with a
# dark variant. Kept as module constants (not CSS variables — email clients
# strip <style> blocks and don't support var(), so every color has to be a
# literal inlined on the element). Every element sets both a background and
# a text color explicitly, and the head declares color-scheme/supported-
# color-schemes as "dark" only — both matter for email specifically:
# clients that auto-invert content for a device's dark mode need to be told
# "this is already dark, don't touch it," otherwise a deliberately-dark
# design can get double-processed into something illegible.
#
# Black base, orange for action/urgency (price, buttons — "hot deal"
# energy), emerald/teal for the "gem" half of the branding (discount
# badges, header accent, the featured-deal card) — a jewel tone on black
# reads like something worth digging for, which is the actual pitch here.
PAGE_BG = "#0a0a0c"
CARD_BG = "#151517"
HEADER_BG = "#000000"
HEADER_ACCENT = "#14b8a6"
ACCENT = "#ff7a1a"
TEXT_PRIMARY = "#f2f2f0"
TEXT_SECONDARY = "#9a9a96"
TEXT_MUTED = "#68685f"
BORDER = "#28282a"
DISCOUNT_BG = "#0d2e29"
DISCOUNT_TEXT = "#2dd4bf"
HERO_BG = "#0f2624"
HERO_BORDER = "#14b8a6"
HERO_TEXT = "#5eead4"


def _render_text_digest(by_category, total, timestamp):
    """Plain-text fallback for clients that don't render HTML."""
    lines = [
        f"{total} hidden gem{'s' if total != 1 else ''} found across "
        f"{len(by_category)} categor{'y' if len(by_category) == 1 else 'ies'} — {timestamp}",
        "",
    ]
    for category_name, gems in by_category.items():
        lines.append(f"=== {category_name} ({len(gems)}) ===")
        for i, gem in enumerate(gems, 1):
            retailer_tag = f" [{gem['retailer_name']}]" if gem["retailer_name"] else ""
            lines.append(f"{i}. {gem['title']}{retailer_tag}")
            if gem["discount_pct"] is not None:
                lines.append(
                    f"   {gem['price_str']} (was {gem['original_price_str']}, "
                    f"{gem['discount_pct']}% off, save {gem['savings_str']})"
                )
            else:
                lines.append(f"   {gem['price_str']}")
            if gem["temperature"] is not None:
                lines.append(f"   {gem['temperature']:g}° community heat")
            lines.append(f"   {'; '.join(gem['reasons'])}")
            if gem["retailer_price_note"]:
                lines.append(f"   {gem['retailer_price_note']}")
            lines.append(f"   {gem['link_url']}")
            lines.append("")
        lines.append("")
    lines.append(
        "Links go to the retailer when a real product link could be resolved, "
        "otherwise to the hotukdeals listing. Prices are parsed automatically "
        "and may be inaccurate — always confirm on the retailer's page before buying."
    )
    return "\n".join(lines).strip()


def _temperature_badge_html(gem):
    """Small heat badge — only rendered when a temperature was actually
    extracted (see TEMPERATURE_RE), separate from whether it was the reason
    this gem qualified, since it's useful context either way."""
    if gem["temperature"] is None:
        return ""
    return (
        f'<td style="padding-left:9px;"><span style="display:inline-block;'
        f'background-color:{HERO_BG};color:{HERO_TEXT};font-size:12px;'
        f'font-weight:800;padding:4px 10px;border-radius:999px;'
        f'white-space:nowrap;letter-spacing:0.01em;">&#128293; {gem["temperature"]:g}&deg;</span></td>'
    )


def _price_block_html(gem):
    if gem["discount_pct"] is not None:
        return f"""
          <td style="font-size:24px;font-weight:800;color:{TEXT_PRIMARY};padding-right:9px;letter-spacing:-0.02em;">{html.escape(gem['price_str'])}</td>
          <td style="font-size:14px;color:{TEXT_MUTED};text-decoration:line-through;padding-right:9px;">{html.escape(gem['original_price_str'])}</td>
          <td><span style="display:inline-block;background-color:{DISCOUNT_BG};color:{DISCOUNT_TEXT};font-size:12px;font-weight:800;padding:4px 10px;border-radius:999px;white-space:nowrap;letter-spacing:0.01em;">{gem['discount_pct']}% OFF</span></td>
          {_temperature_badge_html(gem)}
        """
    return (
        f'<td style="font-size:24px;font-weight:800;color:{TEXT_PRIMARY};letter-spacing:-0.02em;">{html.escape(gem["price_str"])}</td>'
        f'{_temperature_badge_html(gem)}'
    )


def _cta_button_html(url, label="View deal"):
    return f"""
      <table role="presentation" cellpadding="0" cellspacing="0" style="margin-top:16px;"><tr>
        <td style="border-radius:999px;background-color:{ACCENT};box-shadow:0 2px 8px rgba(255,122,26,0.35);">
          <a href="{html.escape(url)}" style="display:inline-block;padding:11px 22px;font-size:13px;font-weight:700;color:#ffffff;text-decoration:none;border-radius:999px;font-family:{FONT_STACK};letter-spacing:0.01em;">{label} &rarr;</a>
        </td>
      </tr></table>
    """


def _retailer_tag_html(gem):
    """Small eyebrow label above the title naming the retailer, when known."""
    if not gem["retailer_name"]:
        return ""
    return (
        f'<div style="font-size:11px;font-weight:700;color:{ACCENT};'
        f'text-transform:uppercase;letter-spacing:0.05em;margin-bottom:5px;'
        f'font-family:{FONT_STACK};">{html.escape(gem["retailer_name"])}</div>'
    )


def _retailer_price_note_html(gem):
    """Small line noting how the retailer's own live price compared to
    hotukdeals' claimed price — only rendered when retailer_price_note is
    set (i.e. the check actually ran and found something to say). Amber for
    "higher than shown" (the discrepancy worth double-checking before
    buying), teal for "confirmed" or "even lower" (good news either way)."""
    note = gem["retailer_price_note"]
    if not note:
        return ""
    color = ACCENT if "higher" in note else DISCOUNT_TEXT
    return (
        f'<div style="font-size:12px;color:{color};margin-top:5px;'
        f'font-weight:600;font-family:{FONT_STACK};">{html.escape(note)}</div>'
    )


def _gem_card_html(gem):
    title = html.escape(gem["title"])
    reasons = html.escape("; ".join(gem["reasons"]))
    cta_label = f"View at {gem['retailer_name']}" if gem["retailer_name"] else "View deal"

    return f"""
    <tr><td style="padding:0 32px 16px 32px;">
      <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border:1px solid {BORDER};border-radius:12px;box-shadow:0 1px 4px rgba(0,0,0,0.35);">
        <tr><td style="padding:20px 22px;">
          {_retailer_tag_html(gem)}
          <div style="font-size:15px;font-weight:600;color:{TEXT_PRIMARY};line-height:1.45;font-family:{FONT_STACK};">{title}</div>
          <table role="presentation" cellpadding="0" cellspacing="0" style="margin-top:12px;"><tr>{_price_block_html(gem)}</tr></table>
          <div style="font-size:12px;color:{TEXT_SECONDARY};margin-top:9px;font-family:{FONT_STACK};">{reasons}</div>
          {_retailer_price_note_html(gem)}
          {_cta_button_html(gem['link_url'], label=cta_label)}
        </td></tr>
      </table>
    </td></tr>
    """


def _hero_html(top_gem):
    """Featured card for the single best discount of the run, falling back to
    the hottest community-voted deal if nothing has a known discount —
    skipped entirely only if neither signal is available for anything."""
    if top_gem is None:
        return ""
    title = html.escape(top_gem["title"])
    category = html.escape(top_gem["category"])
    eyebrow = f"{category} &middot; {html.escape(top_gem['retailer_name'])}" if top_gem["retailer_name"] else category
    reasons = html.escape("; ".join(top_gem["reasons"]))
    cta_label = f"Grab this deal at {top_gem['retailer_name']}" if top_gem["retailer_name"] else "Grab this deal"
    return f"""
    <tr><td style="padding:28px 32px 4px 32px;">
      <span style="display:inline-block;background-color:{HEADER_BG};color:{HERO_TEXT};font-size:11px;font-weight:800;padding:5px 12px;border-radius:999px;letter-spacing:0.04em;text-transform:uppercase;font-family:{FONT_STACK};border:1px solid {HERO_BORDER};">&#9733; Best deal this run</span>
    </td></tr>
    <tr><td style="padding:12px 32px 0 32px;">
      <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background-color:{HERO_BG};border:1px solid {HERO_BORDER};border-radius:14px;">
        <tr><td style="padding:22px 24px;">
          <div style="font-size:11px;font-weight:700;color:{HERO_TEXT};text-transform:uppercase;letter-spacing:0.05em;margin-bottom:6px;font-family:{FONT_STACK};">{eyebrow}</div>
          <div style="font-size:17px;font-weight:700;color:{TEXT_PRIMARY};line-height:1.4;font-family:{FONT_STACK};">{title}</div>
          <table role="presentation" cellpadding="0" cellspacing="0" style="margin-top:12px;"><tr>{_price_block_html(top_gem)}</tr></table>
          <div style="font-size:12px;color:{TEXT_SECONDARY};margin-top:9px;font-family:{FONT_STACK};">{reasons}</div>
          {_retailer_price_note_html(top_gem)}
          {_cta_button_html(top_gem['link_url'], label=cta_label)}
        </td></tr>
      </table>
    </td></tr>
    """


def _render_html_digest(by_category, total, timestamp, top_gem):
    """Card-based HTML digest, table-layout + inline styles throughout since
    that's what actually renders consistently across Gmail/Outlook/Apple Mail."""
    category_count = len(by_category)
    sections = []
    for category_name, gems in by_category.items():
        sections.append(f"""
        <tr><td style="padding:26px 32px 12px 32px;">
          <table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr>
            <td style="font-size:16px;font-weight:700;color:{TEXT_PRIMARY};font-family:{FONT_STACK};">{html.escape(category_name)}</td>
            <td align="right"><span style="display:inline-block;background-color:{PAGE_BG};color:{TEXT_SECONDARY};font-size:12px;font-weight:700;padding:4px 10px;border-radius:999px;font-family:{FONT_STACK};">{len(gems)} deal{'s' if len(gems) != 1 else ''}</span></td>
          </tr></table>
          <div style="border-bottom:1px solid {BORDER};margin-top:10px;"></div>
        </td></tr>
        """)
        for gem in gems:
            sections.append(_gem_card_html(gem))

    body = "".join(sections)

    return f"""\
<!doctype html>
<html>
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<meta name="color-scheme" content="dark">
<meta name="supported-color-schemes" content="dark">
<title>Hidden gem deals</title>
</head>
<body style="margin:0;padding:0;background-color:{PAGE_BG};">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background-color:{PAGE_BG};padding:24px 0;">
<tr><td align="center">
<table role="presentation" width="600" cellpadding="0" cellspacing="0" style="max-width:600px;width:100%;background-color:{CARD_BG};border-radius:16px;overflow:hidden;box-shadow:0 4px 20px rgba(20,184,166,0.15);">
<tr><td style="background-color:{HEADER_BG};padding:30px 32px 24px 32px;border-bottom:3px solid {HEADER_ACCENT};">
  <div style="color:#ffffff;font-size:21px;font-weight:800;font-family:{FONT_STACK};letter-spacing:-0.01em;">&#9670;&nbsp; Hidden Gem Deals</div>
  <div style="color:{TEXT_SECONDARY};font-size:13px;margin-top:7px;font-family:{FONT_STACK};">
    {total} deal{'s' if total != 1 else ''} found across {category_count} categor{'y' if category_count == 1 else 'ies'} &middot; {timestamp}
  </div>
</td></tr>
{_hero_html(top_gem)}
{body}
<tr><td style="padding:22px 32px 28px 32px;background-color:{PAGE_BG};border-top:1px solid {BORDER};">
  <div style="font-size:11px;color:{TEXT_MUTED};line-height:1.6;font-family:{FONT_STACK};">
    Prices are parsed from hotukdeals listings and may be inaccurate — always confirm on the retailer's page before buying.<br>
    Sent automatically by deal_finder.py, twice a day.
  </div>
</td></tr>
</table>
</td></tr>
</table>
</body>
</html>
"""


def send_digest_email(all_gems):
    """One email covering every new gem found this run, grouped by category,
    instead of a separate email per deal. Sent as HTML with a plain-text
    fallback part for clients that don't render HTML."""
    by_category = {}
    for gem in all_gems:
        by_category.setdefault(gem["category"], []).append(gem)

    # Best discount first within each category; undiscounted "cheap outright"
    # gems (no discount_pct) sort after the discounted ones, highest
    # community temperature first among those (falls back to page order,
    # i.e. no reordering, when temperature is unknown for all of them).
    for gems in by_category.values():
        # Laptop categories sort by best CPU + storage before any of that.
        gems.sort(key=lambda g: (-(g["rank"] or 0), g["discount_pct"] is None, -(g["discount_pct"] or 0), -(g["temperature"] or 0)))

    top_gem = max(
        (g for g in all_gems if g["discount_pct"] is not None),
        key=lambda g: g["discount_pct"],
        default=None,
    )
    if top_gem is None:
        # No discounted gem this run — fall back to the hottest one by
        # community temperature, if any, so the hero card only goes empty
        # when nothing at all stood out on either signal.
        top_gem = max(
            (g for g in all_gems if g["temperature"] is not None),
            key=lambda g: g["temperature"],
            default=None,
        )

    total = len(all_gems)
    timestamp = datetime.now(timezone.utc).strftime("%d %b %Y, %H:%M UTC")
    subject = (
        f"{total} hidden gem{'s' if total != 1 else ''} found across "
        f"{len(by_category)} categor{'y' if len(by_category) == 1 else 'ies'}"
    )

    text_body = _render_text_digest(by_category, total, timestamp)
    html_body = _render_html_digest(by_category, total, timestamp, top_gem)
    return send_email(subject, text_body, html_body=html_body)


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

    timestamp = datetime.now(timezone.utc).strftime("%d %b %Y, %H:%M UTC")
    lines = [f"Ran fine, nothing new to flag — {timestamp}.", ""]
    total_listings = 0
    for h in health:
        if h is None:
            continue
        if h["fetch_ok"]:
            lines.append(f"- {h['name']}: checked {h['listings_found']} listing(s), nothing matched")
            total_listings += h["listings_found"]
        else:
            lines.append(f"- {h['name']}: fetch failed, see the health-check email for detail")
    lines += [
        "",
        f"{total_listings} listing(s) checked across {len(health)} categor{'y' if len(health) == 1 else 'ies'} "
        f"this run — none were new and cheap/discounted enough to count as a gem.",
    ]
    send_email("Deal finder: no new gems this run", "\n".join(lines))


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
        f"Retailer-link resolution failed for all {len(all_gems)} gem(s) this "
        f"run — every link fell back to the hotukdeals thread instead of the "
        f"retailer page. hotukdeals may have changed the embedded JSON "
        f"resolve_retailer_link() relies on (merchantName / "
        f"linkCloakedItemMainButton), or started blocking that request."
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

    lines = [
        "deal_finder.py may not be working correctly — one or more categories "
        "returned far fewer listings than normal, failed to fetch at all, or "
        "retailer-link resolution broke.",
        "",
    ]
    for h in problems:
        if not h["fetch_ok"]:
            lines.append(f"- {h['name']} ({h['source_url']}): fetch failed — {h['detail']}")
        else:
            lines.append(
                f"- {h['name']} ({h['source_url']}): only {h['listings_found']} "
                f"listing(s) found on the page (normally 10+)"
            )
    if retailer_problem:
        lines.append(f"- {retailer_problem}")
    lines += [
        "",
        "Likely causes: hotukdeals changed its page layout so the scraper's "
        "selectors no longer match, or the request got rate-limited/blocked "
        "(e.g. by GitHub Actions' IP range).",
        "",
        "If you're not sure how to fix this yourself, paste this email along "
        "with deal_finder.py to an AI coding assistant and ask it to investigate.",
    ]
    warning_names = [h["name"] for h in problems]
    if retailer_problem:
        warning_names.append("retailer-link resolution")
    print(f"::warning::Scanner health check failed for: {', '.join(warning_names)}")
    send_email("Deal finder health check failed", "\n".join(lines))


def main():
    categories = load_json(CATEGORIES_FILE, [])
    state = load_json(STATE_FILE, {})

    if not categories:
        print("No categories configured in watch_categories.json — nothing to do.")
        return

    all_gems = []
    retailer_price_budget = {"remaining": MAX_RETAILER_PRICE_CHECKS_PER_RUN}
    health = [process_category(category, state, all_gems, retailer_price_budget) for category in categories]

    # Only remember deals once the email about them has gone out. Saving first
    # meant a failed send lost those deals for good.
    if all_gems and not send_digest_email(all_gems):
        print("::error::Digest not sent, so these deals will be retried next run.")
        return 1
    save_json(STATE_FILE, state)

    if not all_gems:
        print("No new gems across any category this run.")
        send_status_ping(health)

    check_scanner_health(health, all_gems)

    print("Done.")


if __name__ == "__main__":
    sys.exit(main())
