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

import html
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


def build_gem_entry(category_name, title, url, current_price, original_price, reasons, currency):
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
        "reasons": reasons,
    }


def process_category(category, state, all_gems):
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

        try:
            text = nearby_text(deal["anchor"])
            current_price, original_price = extract_prices(text)
            reasons = evaluate_deal(deal["title"], current_price, original_price, category)
        except Exception as e:
            # One malformed listing shouldn't take down the whole run — skip it,
            # leave it unmarked in `seen` so it gets another chance next time.
            print(f"  [!] Skipping unparseable deal: {deal['title'][:60]} ({e})")
            continue

        seen.add(deal["url"])  # mark as seen either way, so we don't re-check non-matches forever

        if reasons:
            print(f"  [+] Gem: {deal['title'][:70]} -> {reasons}")
            all_gems.append(build_gem_entry(name, deal["title"], deal["url"], current_price, original_price, reasons, category["currency"]))
            new_gems += 1

    # Trim state so it doesn't grow forever.
    cat_state["seen_urls"] = list(seen)[-MAX_SEEN_PER_CATEGORY:]
    cat_state["last_checked"] = datetime.now(timezone.utc).isoformat()
    if new_gems == 0:
        print("  No new gems this run.")


FONT_STACK = "-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif"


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
            lines.append(f"{i}. {gem['title']}")
            if gem["discount_pct"] is not None:
                lines.append(
                    f"   {gem['price_str']} (was {gem['original_price_str']}, "
                    f"{gem['discount_pct']}% off, save {gem['savings_str']})"
                )
            else:
                lines.append(f"   {gem['price_str']}")
            lines.append(f"   {'; '.join(gem['reasons'])}")
            lines.append(f"   {gem['url']}")
            lines.append("")
        lines.append("")
    lines.append(
        "Prices are parsed from hotukdeals listings and may be inaccurate — "
        "always confirm on the retailer's page before buying."
    )
    return "\n".join(lines).strip()


def _gem_card_html(gem):
    title = html.escape(gem["title"])
    url = html.escape(gem["url"])
    reasons = html.escape("; ".join(gem["reasons"]))

    if gem["discount_pct"] is not None:
        price_row = f"""
          <td style="font-size:22px;font-weight:800;color:#111827;padding-right:8px;">{html.escape(gem['price_str'])}</td>
          <td style="font-size:14px;color:#9ca3af;text-decoration:line-through;padding-right:8px;">{html.escape(gem['original_price_str'])}</td>
          <td><span style="background-color:#dcfce7;color:#166534;font-size:12px;font-weight:700;padding:3px 9px;border-radius:999px;white-space:nowrap;">{gem['discount_pct']}% OFF</span></td>
        """
    else:
        price_row = f'<td style="font-size:22px;font-weight:800;color:#111827;">{html.escape(gem["price_str"])}</td>'

    return f"""
    <tr><td style="padding:0 32px 16px 32px;">
      <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border:1px solid #e5e7eb;border-radius:10px;">
        <tr><td style="padding:18px 20px;">
          <div style="font-size:15px;font-weight:600;color:#111827;line-height:1.4;font-family:{FONT_STACK};">{title}</div>
          <table role="presentation" cellpadding="0" cellspacing="0" style="margin-top:10px;"><tr>{price_row}</tr></table>
          <div style="font-size:12px;color:#6b7280;margin-top:8px;font-family:{FONT_STACK};">{reasons}</div>
          <table role="presentation" cellpadding="0" cellspacing="0" style="margin-top:14px;"><tr>
            <td style="border-radius:6px;background-color:#2563eb;">
              <a href="{url}" style="display:inline-block;padding:10px 18px;font-size:13px;font-weight:600;color:#ffffff;text-decoration:none;border-radius:6px;font-family:{FONT_STACK};">View deal &rarr;</a>
            </td>
          </tr></table>
        </td></tr>
      </table>
    </td></tr>
    """


def _render_html_digest(by_category, total, timestamp):
    """Card-based HTML digest, table-layout + inline styles throughout since
    that's what actually renders consistently across Gmail/Outlook/Apple Mail."""
    category_count = len(by_category)
    sections = []
    for category_name, gems in by_category.items():
        sections.append(f"""
        <tr><td style="padding:24px 32px 12px 32px;">
          <div style="font-size:13px;font-weight:700;color:#111827;text-transform:uppercase;letter-spacing:0.06em;border-bottom:2px solid #e5e7eb;padding-bottom:10px;font-family:{FONT_STACK};">
            {html.escape(category_name)} &middot; {len(gems)} deal{'s' if len(gems) != 1 else ''}
          </div>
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
<title>Hidden gem deals</title>
</head>
<body style="margin:0;padding:0;background-color:#f4f4f7;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background-color:#f4f4f7;padding:24px 0;">
<tr><td align="center">
<table role="presentation" width="600" cellpadding="0" cellspacing="0" style="max-width:600px;width:100%;background-color:#ffffff;border-radius:12px;overflow:hidden;">
<tr><td style="background-color:#111827;padding:28px 32px;">
  <div style="color:#ffffff;font-size:20px;font-weight:700;font-family:{FONT_STACK};">Hidden Gem Deals</div>
  <div style="color:#9ca3af;font-size:13px;margin-top:6px;font-family:{FONT_STACK};">
    {total} deal{'s' if total != 1 else ''} found across {category_count} categor{'y' if category_count == 1 else 'ies'} &middot; {timestamp}
  </div>
</td></tr>
{body}
<tr><td style="padding:20px 32px 26px 32px;background-color:#f9fafb;border-top:1px solid #e5e7eb;">
  <div style="font-size:11px;color:#9ca3af;line-height:1.6;font-family:{FONT_STACK};">
    Prices are parsed from hotukdeals listings and may be inaccurate — always confirm on the retailer's page before buying.<br>
    Sent automatically by deal_finder.py every 6 hours.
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
    # gems (no discount_pct) sort after the discounted ones.
    for gems in by_category.values():
        gems.sort(key=lambda g: (g["discount_pct"] is None, -(g["discount_pct"] or 0)))

    total = len(all_gems)
    timestamp = datetime.now(timezone.utc).strftime("%d %b %Y, %H:%M UTC")
    subject = (
        f"{total} hidden gem{'s' if total != 1 else ''} found across "
        f"{len(by_category)} categor{'y' if len(by_category) == 1 else 'ies'}"
    )

    text_body = _render_text_digest(by_category, total, timestamp)
    html_body = _render_html_digest(by_category, total, timestamp)
    send_email(subject, text_body, html_body=html_body)


def main():
    categories = load_json(CATEGORIES_FILE, [])
    state = load_json(STATE_FILE, {})

    if not categories:
        print("No categories configured in watch_categories.json — nothing to do.")
        return

    all_gems = []
    for category in categories:
        process_category(category, state, all_gems)

    save_json(STATE_FILE, state)

    if all_gems:
        send_digest_email(all_gems)
    else:
        print("No new gems across any category this run — no email sent.")

    print("Done.")


if __name__ == "__main__":
    sys.exit(main())
