#!/usr/bin/env python3
"""
Hidden-gem deal finder.

Unlike check_prices.py (which watches ONE fixed product URL), this scans a
whole listings page — e.g. a hotukdeals category/tag page — and flags any
deal that matches your criteria: either cheap enough outright, or discounted
enough off its original price. Good for "find me a laptop for my dad" style
browsing rather than tracking one specific item.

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
from datetime import datetime, timezone

import requests
from bs4 import BeautifulSoup

from notify import send_email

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


def nearby_text(anchor_tag):
    """Grab text from the link's container (title + description) so we can
    find price mentions that live outside the <a> tag itself."""
    container = anchor_tag
    for _ in range(4):
        if container.parent is None:
            break
        container = container.parent
        text = container.get_text(" ", strip=True)
        if len(text) > 40:  # got a reasonably sized chunk, e.g. a whole deal card
            return text
    return anchor_tag.get_text(" ", strip=True)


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


def evaluate_deal(title, current_price, original_price, category):
    reasons = []
    if current_price is not None and current_price <= category["max_price"]:
        reasons.append(f"cheap: {category['currency']}{current_price:.2f} <= threshold {category['currency']}{category['max_price']:.2f}")

    if original_price and current_price:
        discount_pct = round((1 - current_price / original_price) * 100)
        if discount_pct >= category.get("min_discount_percent", 101):
            reasons.append(f"{discount_pct}% off (was {category['currency']}{original_price:.2f})")

    return reasons


def send_gem_alert(category_name, title, url, current_price, reasons, currency):
    price_str = f"{currency}{current_price:.2f}" if current_price is not None else "price unclear"
    subject = f"Hidden gem ({category_name}): {title[:60]}"
    body = (
        f"{title}\n\n"
        f"{price_str} — {'; '.join(reasons)}\n\n"
        f"{url}"
    )
    send_email(subject, body)


def process_category(category, state):
    name = category["name"]
    print(f"Scanning: {name} ({category['source_url']})")
    cat_state = state.setdefault(name, {"seen_urls": []})
    seen = set(cat_state["seen_urls"])

    try:
        resp = requests.get(category["source_url"], headers=HEADERS, timeout=20)
        resp.raise_for_status()
    except requests.RequestException as e:
        print(f"  [!] Failed to fetch listing page: {e}")
        return

    soup = BeautifulSoup(resp.text, "html.parser")
    deal_links = find_deal_links(soup, category["source_url"])
    print(f"  Found {len(deal_links)} deal links on the page.")

    new_gems = 0
    for deal in deal_links:
        if deal["url"] in seen:
            continue

        if not matches_keywords(deal["title"], category.get("include_keywords", []),
                                 category.get("exclude_keywords", [])):
            continue

        text = nearby_text(deal["anchor"])
        current_price, original_price = extract_prices(text)

        reasons = evaluate_deal(deal["title"], current_price, original_price, category)

        seen.add(deal["url"])  # mark as seen either way, so we don't re-check non-matches forever

        if reasons:
            print(f"  [+] Gem: {deal['title'][:70]} -> {reasons}")
            send_gem_alert(name, deal["title"], deal["url"], current_price, reasons, category["currency"])
            new_gems += 1

    # Trim state so it doesn't grow forever.
    cat_state["seen_urls"] = list(seen)[-MAX_SEEN_PER_CATEGORY:]
    cat_state["last_checked"] = datetime.now(timezone.utc).isoformat()
    if new_gems == 0:
        print("  No new gems this run.")


def main():
    categories = load_json(CATEGORIES_FILE, [])
    state = load_json(STATE_FILE, {})

    if not categories:
        print("No categories configured in watch_categories.json — nothing to do.")
        return

    for category in categories:
        process_category(category, state)

    save_json(STATE_FILE, state)
    print("Done.")


if __name__ == "__main__":
    sys.exit(main())
