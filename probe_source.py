#!/usr/bin/env python3
"""
One-off diagnostic tool for evaluating a candidate new deal-source site
before writing real scraping logic for it. Fetches a URL and reports
structural findings (candidate deal-link patterns, sample hrefs/text, most
common path segments) to the run log, without committing to any specific
URL-pattern or selector guess — the point is to look at real evidence
before writing a parser, not after.

This project's dev environment has no outbound access to any deal-site
candidate (same strict egress allowlist that blocks hotukdeals.com
directly — confirmed for latestdeals.co.uk, forums.moneysavingexpert.com,
and vouchercodes.co.uk too), so this can only usefully be run from GitHub
Actions, where real internet access exists. See "Adding a new source" in
the README for the full two-phase process this tool is step one of.

Run manually with:  python probe_source.py <url> [<url> ...]
Or via the workflow: Actions tab -> Run workflow -> check "probe_new_sources".
"""

import sys
from collections import Counter
from urllib.parse import urlsplit

import requests
from bs4 import BeautifulSoup

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-GB,en;q=0.9",
}

# Candidate URL-path conventions worth counting first — not assumed to be
# right, just the most likely patterns across UK deal/forum sites (deal
# aggregators tend to use /deals/ or /deal/, forums use /showthread.php,
# /discussion/, or /thread/, voucher sites use /vouchers/ or similar).
# Whichever of these (if any) shows up with real volume is a genuine
# signal; the "most common path segments" fallback below is what actually
# reveals the right answer when none of these guesses land.
CANDIDATE_PATTERNS = [
    "/deals/", "/deal/", "/offer/", "/offers/", "/showthread.php",
    "/discussion/", "/thread/", "/vouchers/", "/voucher-codes/",
]


def extract_path_segment(href, base_netloc):
    """First path segment of `href`, resolving it against `base_netloc` so
    both relative hrefs and absolute same-site URLs count the same way.
    Returns None for off-site links, fragments, or scheme-only hrefs —
    those aren't candidate deal links on this site."""
    if href.startswith(("#", "mailto:", "tel:", "javascript:")):
        return None
    parsed = urlsplit(href)
    if parsed.netloc and parsed.netloc != base_netloc:
        return None  # off-site link
    segments = [p for p in parsed.path.split("/") if p]
    return segments[0] if segments else None


def probe(url):
    print(f"\n=== Probing {url} ===")
    try:
        resp = requests.get(url, headers=HEADERS, timeout=20)
    except requests.RequestException as e:
        print(f"  [!] Fetch failed: {type(e).__name__}: {e}")
        return

    print(f"  HTTP {resp.status_code}, {len(resp.text)} bytes")
    if resp.status_code != 200:
        print("  [!] Non-200 status — this site may be blocking the request "
              "entirely (worth checking the response body for a CAPTCHA/"
              "block-page signature before assuming a plain-request "
              "approach will work at all for this source).")

    base_netloc = urlsplit(url).netloc
    soup = BeautifulSoup(resp.text, "html.parser")
    all_links = soup.find_all("a", href=True)
    print(f"  Total <a href> tags on page: {len(all_links)}")

    pattern_counts = Counter()
    for a in all_links:
        href = a["href"]
        for pattern in CANDIDATE_PATTERNS:
            if pattern in href:
                pattern_counts[pattern] += 1

    if pattern_counts:
        print("  Candidate deal-link pattern matches:")
        for pattern, count in pattern_counts.most_common():
            print(f"    {pattern!r}: {count} link(s)")

        top_pattern = pattern_counts.most_common(1)[0][0]
        print(f"\n  Sample links matching {top_pattern!r} (up to 8):")
        shown = 0
        for a in all_links:
            if top_pattern in a["href"] and shown < 8:
                title = a.get_text(strip=True)[:80]
                print(f"    href={a['href'][:120]!r}")
                print(f"      text={title!r}")
                shown += 1
    else:
        print("  None of the guessed candidate patterns matched anything.")

    # Fallback signal that doesn't depend on any guess being right: the
    # most common first path segment on the page overall. This is what
    # actually reveals the real convention when every pattern above misses
    # — e.g. a site's own nav/category structure, which is often how you
    # find the *real* deals-listing URL when you land on a general
    # homepage rather than a deals-specific page (see MSE forums: the top
    # segment turned out to be its category nav, not a deal link itself).
    path_segments = Counter()
    for a in all_links:
        segment = extract_path_segment(a["href"], base_netloc)
        if segment:
            path_segments[segment] += 1
    if path_segments:
        print("\n  Most common first path segments on this page (the real")
        print("  fallback signal if the guessed patterns above found little):")
        top_segments = path_segments.most_common(10)
        for segment, count in top_segments:
            print(f"    /{segment}/: {count}")

        # For the top 3 segments not already covered by a candidate-pattern
        # sample above, show real href+text pairs — this is what actually
        # lets you spot "oh, /categories/deals-and-vouchers is the one I
        # want" instead of just knowing /categories/ is common.
        already_shown = {p.strip("/") for p in pattern_counts}
        print("\n  Sample links for the top segments not already shown above:")
        for segment, _ in top_segments[:3]:
            if segment in already_shown:
                continue
            print(f"    Segment /{segment}/:")
            shown = 0
            for a in all_links:
                if extract_path_segment(a["href"], base_netloc) == segment and shown < 6:
                    title = a.get_text(strip=True)[:70]
                    print(f"      href={a['href'][:110]!r}  text={title!r}")
                    shown += 1


def main():
    urls = sys.argv[1:]
    if not urls:
        print("Usage: python probe_source.py <url> [<url> ...]")
        return 1
    for url in urls:
        probe(url)
    return 0


if __name__ == "__main__":
    sys.exit(main())
