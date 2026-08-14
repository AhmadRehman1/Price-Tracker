#!/usr/bin/env python3
"""
Price-drop tracker.

Reads products.json, fetches each product page, extracts the current price,
compares it to a threshold, and emails you when the price is at or below
that threshold. Keeps state in state.json so it doesn't spam the same
alert every run.

Run manually with:  python check_prices.py
"""

import json
import os
import re
import sys
from datetime import datetime, timezone

import requests
from bs4 import BeautifulSoup

from notify import send_email

PRODUCTS_FILE = "products.json"
STATE_FILE = "state.json"

HEADERS = {
    # A real browser UA. Plenty of retailers block the default python-requests UA.
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-GB,en;q=0.9",
}

PRICE_CLEAN_RE = re.compile(r"[^\d.,]")


def load_json(path, default):
    if not os.path.exists(path):
        return default
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def save_json(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def parse_price_string(raw):
    """Turn '£1,249.99' / '1249,99' / '1249.99' into a float, or None."""
    if raw is None:
        return None
    cleaned = PRICE_CLEAN_RE.sub("", str(raw)).strip()
    if not cleaned:
        return None
    # Handle "1.249,99" (European) vs "1,249.99" (UK/US) style thousands separators.
    if "," in cleaned and "." in cleaned:
        if cleaned.rfind(",") > cleaned.rfind("."):
            cleaned = cleaned.replace(".", "").replace(",", ".")
        else:
            cleaned = cleaned.replace(",", "")
    elif "," in cleaned:
        # Ambiguous: "1249,99" (decimal) vs "1,249" (thousands). Assume decimal
        # only if exactly two digits follow the comma.
        parts = cleaned.split(",")
        if len(parts[-1]) == 2:
            cleaned = cleaned.replace(",", ".")
        else:
            cleaned = cleaned.replace(",", "")
    try:
        return float(cleaned)
    except ValueError:
        return None


def extract_from_jsonld(soup):
    """Look for schema.org Product/Offer price in <script type="application/ld+json">."""
    for tag in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(tag.string or "")
        except (json.JSONDecodeError, TypeError):
            continue
        candidates = data if isinstance(data, list) else [data]
        for item in candidates:
            if not isinstance(item, dict):
                continue
            # Sometimes wrapped in @graph
            graph = item.get("@graph")
            nodes = graph if isinstance(graph, list) else [item]
            for node in nodes:
                if not isinstance(node, dict):
                    continue
                offers = node.get("offers")
                if isinstance(offers, list):
                    offers = offers[0] if offers else None
                if isinstance(offers, dict) and offers.get("price"):
                    price = parse_price_string(offers.get("price"))
                    if price:
                        return price
    return None


def extract_from_meta(soup):
    """Look for common price meta tags used by Shopify/OpenGraph-style sites."""
    meta_names = [
        ("property", "product:price:amount"),
        ("property", "og:price:amount"),
        ("itemprop", "price"),
    ]
    for attr, name in meta_names:
        tag = soup.find("meta", attrs={attr: name})
        if tag and tag.get("content"):
            price = parse_price_string(tag["content"])
            if price:
                return price
    return None


def extract_from_selector(soup, selector):
    if not selector:
        return None
    el = soup.select_one(selector)
    if not el:
        return None
    return parse_price_string(el.get_text())


def get_price(product):
    url = product["url"]
    try:
        resp = requests.get(url, headers=HEADERS, timeout=20)
        resp.raise_for_status()
    except requests.RequestException as e:
        print(f"  [!] Failed to fetch {url}: {e}")
        return None

    soup = BeautifulSoup(resp.text, "html.parser")

    # Try in order of reliability.
    price = extract_from_selector(soup, product.get("selector"))
    if price is None:
        price = extract_from_jsonld(soup)
    if price is None:
        price = extract_from_meta(soup)

    return price


def send_price_alert(product, price, previous_price):
    currency = product.get("currency", "")
    drop_note = ""
    if previous_price and previous_price > price:
        drop_note = f" (down from {currency}{previous_price:.2f})"

    subject = f"Price drop: {product['name']} — {currency}{price:.2f}"
    body = (
        f"{product['name']}\n\n"
        f"Now {currency}{price:.2f}{drop_note}\n"
        f"Threshold was {currency}{product['threshold']:.2f}\n\n"
        f"{product['url']}"
    )
    send_email(subject, body)


def main():
    products = load_json(PRODUCTS_FILE, [])
    state = load_json(STATE_FILE, {})

    if not products:
        print("No products configured in products.json — nothing to do.")
        # Write state.json even when empty: the workflow's commit step does a
        # literal `git add state.json`, which hard-fails ("pathspec did not
        # match any files") if the file has never existed at all.
        save_json(STATE_FILE, state)
        return

    now = datetime.now(timezone.utc).isoformat()

    for product in products:
        name = product["name"]
        print(f"Checking: {name}")
        price = get_price(product)
        entry = state.get(name, {"last_price": None, "last_alert_price": None})

        if price is None:
            print("  [!] Could not extract a price from this page. "
                  "You may need to set a custom 'selector' for it in products.json.")
            entry["last_checked"] = now
            entry["last_error"] = "price not found"
            state[name] = entry
            continue

        print(f"  Current price: {product.get('currency', '')}{price:.2f}")

        previous_price = entry.get("last_price")
        last_alert_price = entry.get("last_alert_price")

        below_threshold = price <= product["threshold"]
        # Alert if we've never alerted at this level, or price has dropped further since.
        should_alert = below_threshold and (
            last_alert_price is None or price < last_alert_price - 0.01
        )

        if should_alert:
            send_price_alert(product, price, previous_price)
            entry["last_alert_price"] = price

        entry["last_price"] = price
        entry["last_checked"] = now
        entry.pop("last_error", None)
        state[name] = entry

    save_json(STATE_FILE, state)
    print("Done.")


if __name__ == "__main__":
    sys.exit(main())
