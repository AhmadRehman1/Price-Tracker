#!/usr/bin/env python3
"""
Retailer price verification: fetches a retailer's own live price for a
resolved deal URL, to cross-check against hotukdeals' community-submitted
price. deal_finder.py already resolves which retailer a gem points to
(resolve_retailer_link in deal_finder.py); this module is the next step —
actually reading that retailer's page to see what they're charging right
now, rather than trusting hotukdeals' possibly-stale "was"/"now" prices.

Why a real browser instead of `requests` (like everywhere else in this
project): direct `requests` calls to these retailers return 403 Forbidden
(confirmed by testing Currys, Argos, and AO.com directly — see README).
A real headless browser has a materially different fingerprint (TLS/HTTP2
handshake, JS execution, no `python-requests` User-Agent) that clears some
of that without any deception beyond "using an actual browser" — stealth
patches (playwright-stealth) go further, masking known automation tells
(navigator.webdriver, etc.) for sites that check more than the naive stuff.
Both are free and don't touch retailer IP-blocking specifically, if that's
what's actually happening — see get_retailer_price's ScraperAPI fallback
and the README's "Retailer price verification" section for that case, and
for the honest caveat that none of this has been checked against a real
retailer page from this project's own dev environment (network-blocked by
sandbox policy — same situation TEMPERATURE_RE was in before its first
live run).

Every function here is written to fail toward None, never an exception —
a retailer page this can't read shouldn't stop a gem from being flagged,
only lose the "confirmed against the retailer" detail on that one gem.
"""

import json
import os
import re

# schema.org Product/Offer structured data is the most reliable signal
# across *different* retailers specifically because it's retailer-agnostic:
# most UK e-commerce sites embed it for Google Shopping/rich-snippet SEO
# regardless of how their own page is actually laid out, so this doesn't
# need per-retailer tuning the way a CSS-class regex would.
JSON_LD_SCRIPT_RE = re.compile(
    r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
    re.DOTALL | re.IGNORECASE,
)

# Open Graph / Facebook commerce meta tags — a second, also retailer-
# agnostic fallback when a page has these but skipped full JSON-LD.
OG_PRICE_RE = re.compile(
    r'<meta[^>]+property=["\'](?:product:price:amount|og:price:amount)["\'][^>]+content=["\']([\d.,]+)["\']',
    re.IGNORECASE,
)

# Last-resort heuristic: a £ amount sitting inside an element whose class
# or id mentions "price". Retailer-specific and the least reliable of the
# three — real markup varies enormously — kept only as a fallback for
# pages with neither structured-data signal above.
PRICE_ATTR_RE = re.compile(
    r'(?:class|id)=["\'][^"\']*price[^"\']*["\'][^>]*>\s*£\s?(\d[\d,]*(?:\.\d{1,2})?)',
    re.IGNORECASE,
)


def _to_float(value):
    """Returns None (not just on unparseable input, but also on any
    non-positive result) rather than trusting whatever number turned up.
    Caught live: a resolved retailer link that landed on a generic/broken
    page (a homepage with a stray query param, not a real product page)
    still matched the markup heuristic against something price-classed
    but unrelated (a cart count, a review count, a "0" default) and
    reported "retailer's live price: £0.00" as if it were real — no
    product genuinely costs £0 or less, so treating a non-positive result
    as "nothing found" here, once, protects every caller rather than
    needing the same check repeated at each extraction strategy."""
    if value is None:
        return None
    try:
        parsed = float(str(value).replace(",", "").replace("£", "").strip())
    except (ValueError, AttributeError):
        return None
    return parsed if parsed > 0 else None


def _price_from_json_ld_node(node):
    """Recurses through a parsed JSON-LD document looking for a Product's
    offer price. Handles the shapes actually seen in the wild: a bare
    Product object, a list of nodes, and an "@graph" wrapper (common when a
    page combines multiple structured-data types in one script tag)."""
    if isinstance(node, list):
        for item in node:
            price = _price_from_json_ld_node(item)
            if price is not None:
                return price
        return None

    if not isinstance(node, dict):
        return None

    if "@graph" in node:
        price = _price_from_json_ld_node(node["@graph"])
        if price is not None:
            return price

    node_type = node.get("@type", "")
    is_product = "Product" in node_type if isinstance(node_type, list) else node_type == "Product"

    if is_product and "offers" in node:
        offers = node["offers"]
        offer_list = offers if isinstance(offers, list) else [offers]
        for offer in offer_list:
            if isinstance(offer, dict):
                price = _to_float(offer.get("price") or offer.get("lowPrice"))
                if price is not None:
                    return price

    return None


def extract_price_from_json_ld(html):
    for match in JSON_LD_SCRIPT_RE.finditer(html):
        try:
            data = json.loads(match.group(1).strip())
        except (json.JSONDecodeError, ValueError):
            continue
        price = _price_from_json_ld_node(data)
        if price is not None:
            return price
    return None


def extract_price_from_opengraph(html):
    match = OG_PRICE_RE.search(html)
    return _to_float(match.group(1)) if match else None


def extract_price_from_markup_heuristic(html):
    match = PRICE_ATTR_RE.search(html)
    return _to_float(match.group(1)) if match else None


def extract_retailer_price(html):
    """Tries each strategy in reliability order; returns the first price
    found, or None if none of them found anything."""
    for extractor in (
        extract_price_from_json_ld,
        extract_price_from_opengraph,
        extract_price_from_markup_heuristic,
    ):
        price = extractor(html)
        if price is not None:
            return price
    return None


def fetch_retailer_page_html(url, timeout_ms=15000):
    """Loads `url` in a real, stealth-patched headless Chromium and returns
    the rendered page's HTML, or None on any failure (missing Playwright
    install, browser launch failure, navigation timeout, retailer-side
    block — all treated the same way: log it, return None, let the caller
    degrade gracefully). Deliberately a fresh browser launch per call
    rather than a shared/reused instance — gems needing this are rare
    enough per run that the simplicity and per-call isolation are worth
    more than the saved startup time."""
    try:
        from playwright.sync_api import sync_playwright
        from playwright_stealth import Stealth
    except ImportError as e:
        print(f"  [!] Playwright not available ({e}) — skipping retailer price check.")
        return None

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                context = browser.new_context(
                    viewport={"width": 1920, "height": 1080},
                    user_agent=(
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
                    ),
                )
                Stealth().apply_stealth_sync(context)
                page = context.new_page()
                page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
                return page.content()
            finally:
                browser.close()
    except Exception as e:
        # Broad on purpose: Playwright raises its own TimeoutError plus a
        # variety of browser-process/protocol errors, none of which should
        # ever take down the whole scan over one retailer's page.
        print(f"  [!] Playwright fetch failed for retailer page ({type(e).__name__}): {e}")
        return None


def fetch_retailer_page_html_via_scraperapi(url, timeout=25):
    """Fallback for sites Playwright alone can't get past — most plausibly
    IP-range blocking, which no browser fingerprint fixes on the same IP
    (see README). Entirely optional: only attempted if SCRAPER_API_KEY is
    set (as a GitHub secret, same pattern as the SMTP secrets), otherwise
    skipped without complaint so the feature still works — just with lower
    coverage on the hardest sites — for anyone who hasn't set one up."""
    api_key = os.environ.get("SCRAPER_API_KEY", "").strip()
    if not api_key:
        return None

    import requests

    try:
        resp = requests.get(
            "https://api.scraperapi.com/",
            params={"api_key": api_key, "url": url, "render": "true"},
            timeout=timeout,
        )
        resp.raise_for_status()
        return resp.text
    except requests.RequestException as e:
        print(f"  [!] ScraperAPI fetch failed for retailer page ({type(e).__name__}): {e}")
        return None


def get_retailer_price(url):
    """Full pipeline for one retailer URL: render the page (Playwright
    first, ScraperAPI fallback if configured and Playwright didn't return
    usable HTML), then extract a price from whichever HTML came back.
    Returns (price, source) — source is "playwright" or "scraperapi" for
    logging/diagnosis, or (None, None) if nothing worked at any stage."""
    html = fetch_retailer_page_html(url)
    source = "playwright"
    if html is None:
        html = fetch_retailer_page_html_via_scraperapi(url)
        source = "scraperapi"
    if html is None:
        return None, None
    price = extract_retailer_price(html)
    return (price, source) if price is not None else (None, None)


def compare_to_retailer_price(hotukdeals_price, retailer_price):
    """Human-readable note on how the retailer's own live price compares to
    hotukdeals' community-submitted one, or None if there's nothing to
    compare (either side unknown). +/-3% tolerance absorbs rounding and
    VAT-inclusive/exclusive display differences rather than flagging noise
    as a discrepancy."""
    if hotukdeals_price is None or retailer_price is None:
        return None
    diff_pct = (retailer_price - hotukdeals_price) / hotukdeals_price * 100
    if abs(diff_pct) <= 3:
        return f"retailer price confirmed: £{retailer_price:.2f}"
    if diff_pct > 0:
        return (
            f"retailer's live price is higher than shown: £{retailer_price:.2f} "
            f"(hotukdeals listing said £{hotukdeals_price:.2f})"
        )
    return f"retailer's live price is even lower: £{retailer_price:.2f}"
