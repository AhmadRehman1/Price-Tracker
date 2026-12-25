#!/usr/bin/env python3
"""
Regression tests for deal_finder.py's parsing/evaluation logic.

Built from hand-crafted HTML/text fixtures rather than saved real hotukdeals
pages — this environment has no outbound access to hotukdeals.com (blocked
by sandbox egress policy), so nothing here is a live-markup validation.
What it does guard is the thing that's actually broken this project twice
before: silent regressions in the parsing/matching/state logic itself
(nearby_text's ancestor climbing, the was-price regex, keyword filtering,
gem eligibility rules, seen-URL bookkeeping) as the code keeps changing.
Run with:  python -m unittest test_deal_finder.py -v
"""

import html
import io
import json
import os
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from unittest import mock

from bs4 import BeautifulSoup

import deal_finder as df


def _live_categories():
    """Loads every category's real, current config straight out of
    watch_categories.json, so audit regression tests can never silently
    drift out of sync with what's actually shipped."""
    with open(df.CATEGORIES_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def _live_category(name):
    for category in _live_categories():
        if category["name"] == name:
            return category
    raise AssertionError(f"No category named {name!r} in {df.CATEGORIES_FILE}")


class ExtractPricesTests(unittest.TestCase):
    def test_current_price_only(self):
        current, original = df.extract_prices("Great Laptop 16GB RAM now £399.99 at Currys")
        self.assertEqual(current, 399.99)
        self.assertIsNone(original)

    def test_was_price_detected(self):
        current, original = df.extract_prices("iPad now £334.00, was £429.00 at Argos")
        self.assertEqual(current, 334.00)
        self.assertEqual(original, 429.00)

    def test_rrp_synonym_for_was(self):
        current, original = df.extract_prices("Kettle £15.00 RRP £25.00")
        self.assertEqual(current, 15.00)
        self.assertEqual(original, 25.00)

    def test_no_price_found(self):
        current, original = df.extract_prices("Sign up for our newsletter for exclusive offers")
        self.assertIsNone(current)
        self.assertIsNone(original)

    def test_comma_thousands_separator(self):
        current, original = df.extract_prices("MacBook Pro £1,249.99 was £1,499.00")
        self.assertEqual(current, 1249.99)
        self.assertEqual(original, 1499.00)

    def test_current_price_excludes_was_price_from_minimum(self):
        # Regression: if the "was" price happens to be the smaller number
        # textually, extract_prices must still not pick it as "current".
        current, original = df.extract_prices("Bundle deal: item was £50.00 now £120.00")
        self.assertEqual(original, 50.00)
        self.assertEqual(current, 120.00)


class ExtractTemperatureTests(unittest.TestCase):
    def test_positive_temperature(self):
        self.assertEqual(df.extract_temperature("iPad Air 11\" M4 748° hot deal at John Lewis"), 748)

    def test_temperature_with_thousands_separator(self):
        self.assertEqual(df.extract_temperature("1,204° Massive TV deal"), 1204)

    def test_negative_temperature(self):
        self.assertEqual(df.extract_temperature("-12° Overpriced accessory bundle"), -12)

    def test_no_temperature_present(self):
        self.assertIsNone(df.extract_temperature("Just a title with no heat score at all"))

    def test_no_degree_symbol_at_all(self):
        self.assertIsNone(df.extract_temperature("Set the oven to 180 degrees for 20 minutes"))

    def test_celsius_oven_temperature_not_mistaken_for_heat_score(self):
        # A Kitchenware listing mentioning "roast at 180°C" must not be
        # misread as a 180° community heat score.
        self.assertIsNone(df.extract_temperature("Air fryer preheats to 180°C in 3 minutes"))

    def test_fahrenheit_oven_temperature_not_mistaken_for_heat_score(self):
        self.assertIsNone(df.extract_temperature("Bake at 350°F for best results"))


class MatchesKeywordsTests(unittest.TestCase):
    def test_exclude_takes_priority_over_include(self):
        self.assertFalse(df.matches_keywords(
            "Refurbished 16GB Laptop", include_keywords=["16gb"], exclude_keywords=["refurbished"]))

    def test_include_required_when_present(self):
        self.assertFalse(df.matches_keywords(
            "8GB Laptop Deal", include_keywords=["16gb"], exclude_keywords=[]))
        self.assertTrue(df.matches_keywords(
            "16GB Laptop Deal", include_keywords=["16gb"], exclude_keywords=[]))

    def test_case_insensitive(self):
        self.assertTrue(df.matches_keywords(
            "iPad AIR deal", include_keywords=["ipad air"], exclude_keywords=[]))

    def test_empty_include_list_matches_everything(self):
        self.assertTrue(df.matches_keywords("Anything at all", include_keywords=[], exclude_keywords=[]))

    def test_kitchenware_regression_cleaning_spray_excluded(self):
        # The actual live bug: a £1.27 cleaning spray cleared Kitchenware's
        # price bar because nothing excluded non-appliance accessories.
        exclude = ["ice cream", "cleaner", "cleaning", "descaler", "replacement", "spare part", "spare parts"]
        self.assertFalse(df.matches_keywords(
            "Elbow Grease Air Fryer Cleaner Spray", include_keywords=[], exclude_keywords=exclude))

    def test_laptop_accessory_audit_regression(self):
        # Same failure mode, audited into the Laptop for Dad category: a
        # cheap 16GB USB stick or RAM kit must not slip through just because
        # it mentions "16GB". Uses the real, current config (see
        # _live_category) so this can't silently drift from what's shipped.
        cat = _live_category("Laptop for Dad")
        for bogus_title in [
            "SanDisk 16GB USB Flash Drive",
            "Crucial 16GB DDR4 RAM Kit for Laptops",
            "Kingston 16GB SD Card Class 10",
        ]:
            self.assertFalse(
                df.matches_keywords(bogus_title, cat["include_keywords"], cat["exclude_keywords"]),
                msg=f"{bogus_title!r} should have been excluded as an accessory, not a laptop",
            )

    def test_laptop_real_spec_wording_is_not_excluded(self):
        # The bug this guards against actually shipped once during this
        # project's own development: an earlier accessory-exclusion pass
        # added bare "ram"/"ssd"/"usb"/"hard drive" to Laptop for Dad's
        # exclude_keywords, which would have silently rejected nearly every
        # real laptop deal — their titles almost universally describe their
        # own spec as "16GB RAM", "512GB SSD", "USB-C ports" etc. Caught via
        # an integration smoke test before shipping, not by a unit test at
        # the time — this locks it down going forward so a future keyword
        # tweak can't reintroduce the same self-defeating collision.
        cat = _live_category("Laptop for Dad")
        for real_title in [
            "Dell Inspiron 15, Intel i5, 16GB RAM, 512GB SSD - £399.99",
            "Lenovo IdeaPad 3 16GB RAM 1TB Hard Drive Laptop, was £549 now £399",
            "HP Laptop 16GB RAM, 2x USB-C, 1x USB-A, now £429.99",
        ]:
            self.assertTrue(
                df.matches_keywords(real_title, cat["include_keywords"], cat["exclude_keywords"]),
                msg=f"{real_title!r} is a genuine laptop deal and should NOT have been excluded",
            )

    def test_used_condition_marker_excluded_regression(self):
        # Live bug: "(Used) Xbox One Consoles 500GB with 5 Year Warranty /
        # Unboxed £65" cleared Gaming's price bar despite explicitly saying
        # it's second-hand — nothing excluded "used" the way refurb/
        # preowned/renewed already were. Checks every category except Dad's,
        # which allow second-hand on purpose: small iPhones are no longer
        # sold new, and refurbs are most of what £400 buys with 16GB.
        for cat in _live_categories():
            if cat["name"].endswith("for Dad"):
                continue
            self.assertFalse(
                df.matches_keywords(f"(Used) Some Product Deal for {cat['name']}",
                                     cat["include_keywords"], cat["exclude_keywords"]),
                msg=f"{cat['name']!r} should exclude '(used)' condition markers",
            )

    def test_used_exclusion_does_not_false_positive_on_unrelated_words(self):
        # "(used)" (parenthetical) rather than bare "used" is deliberate:
        # substring matching means bare "used" would also match inside
        # "unused" (backwards - that means brand new) and "focused".
        cat = _live_category("Gaming")
        for safe_title in [
            "Brand New, Unused Xbox Controller in Sealed Box",
            "Focused Gaming Headset with Noise Cancelling Mic",
        ]:
            self.assertTrue(
                df.matches_keywords(safe_title, cat["include_keywords"], cat["exclude_keywords"]),
                msg=f"{safe_title!r} should not be excluded by the '(used)' condition-marker check",
            )


class EvaluateDealTests(unittest.TestCase):
    def setUp(self):
        self.category = {
            "currency": "£", "max_price": 50, "min_discount_percent": 30,
        }

    def test_cheap_outright_qualifies(self):
        reasons = df.evaluate_deal("Kettle", 40.0, None, None, self.category)
        self.assertTrue(any("cheap" in r for r in reasons))

    def test_above_max_price_no_discount_does_not_qualify(self):
        reasons = df.evaluate_deal("Kettle", 60.0, None, None, self.category)
        self.assertEqual(reasons, [])

    def test_discount_qualifies_even_above_max_price(self):
        reasons = df.evaluate_deal("Coffee Machine", 90.0, 150.0, None, self.category)
        self.assertTrue(any("% off" in r for r in reasons))

    def test_discount_below_threshold_does_not_qualify(self):
        reasons = df.evaluate_deal("Coffee Machine", 140.0, 150.0, None, self.category)
        self.assertEqual(reasons, [])

    def test_hot_temperature_qualifies_on_its_own(self):
        cat = dict(self.category, max_price=1, min_discount_percent=101)  # both unreachable
        reasons = df.evaluate_deal("Trending Item", 999.0, None, 800, cat)
        self.assertTrue(any("hot deal" in r for r in reasons))

    def test_temperature_below_default_threshold_does_not_qualify_alone(self):
        cat = dict(self.category, max_price=1, min_discount_percent=101)
        reasons = df.evaluate_deal("Lukewarm Item", 999.0, None, 50, cat)
        self.assertEqual(reasons, [])

    def test_category_can_override_min_temperature(self):
        cat = dict(self.category, max_price=1, min_discount_percent=101, min_temperature=100)
        reasons = df.evaluate_deal("Item", 999.0, None, 150, cat)
        self.assertTrue(any("hot deal" in r for r in reasons))

    def test_category_can_disable_temperature_signal(self):
        cat = dict(self.category, max_price=1, min_discount_percent=101, min_temperature=999999)
        reasons = df.evaluate_deal("Item", 999.0, None, 5000, cat)
        self.assertEqual(reasons, [])


class NearbyTextTests(unittest.TestCase):
    def _anchor_in(self, html_str):
        soup = BeautifulSoup(html_str, "html.parser")
        return soup.find("a")

    def test_prefers_first_ancestor_containing_price_over_merely_long_text(self):
        html_str = """
        <div>
          <div>
            <a href="/deals/thing-123">A moderately long deal title that exceeds forty characters easily</a>
          </div>
          <div class="price-row">now £399.99, was £499.99</div>
        </div>
        """
        anchor = self._anchor_in(html_str)
        text = df.nearby_text(anchor)
        self.assertIn("£399.99", text)

    def test_falls_back_to_longest_text_when_no_price_within_climb_limit(self):
        html_str = "<div><a href='/deals/thing-123'>A moderately long deal title with no price nearby at all</a></div>"
        anchor = self._anchor_in(html_str)
        text = df.nearby_text(anchor)
        self.assertIn("moderately long deal title", text)

    def test_prefers_own_text_over_a_sibling_listings_price(self):
        # Regression test for a live bug: "Apple AirPods Pro 3 Wireless
        # Earbuds" (no price anywhere in its own title) got flagged as a
        # "gem" at a nonsensical £3.00 - the old code climbed straight to
        # the parent without ever checking the anchor's own text, and on
        # a page with shallow nesting the parent already mixes in a
        # different, cheaper sibling listing's price.
        html_str = """
        <div>
          <a href="/deals/airpods-1">Apple AirPods Pro 3 Wireless Earbuds</a>
          <a href="/deals/cheap-cable-2">USB-C Charging Cable now £3.00</a>
        </div>
        """
        soup = BeautifulSoup(html_str, "html.parser")
        airpods_anchor = soup.find_all("a")[0]
        text = df.nearby_text(airpods_anchor)
        self.assertNotIn("£3.00", text, "must not borrow the sibling listing's price")

    def test_own_text_with_a_real_price_is_used_directly(self):
        html_str = '<div><a href="/deals/thing-1">Real Product now £49.99, was £79.99</a></div>'
        soup = BeautifulSoup(html_str, "html.parser")
        anchor = soup.find("a")
        self.assertEqual(df.nearby_text(anchor), "Real Product now £49.99, was £79.99")


class FindDealLinksTests(unittest.TestCase):
    def test_finds_deal_links_and_dedupes_exact_duplicate_hrefs(self):
        html_str = """
        <html><body>
          <a href="/deals/laptop-deal-123">16GB RAM Laptop, now £399.99</a>
          <a href="/deals/laptop-deal-123">16GB RAM Laptop, now £399.99</a>
          <a href="/vote/up/123">+</a>
          <a href="/deals/tv-deal-456">Huge 65 inch TV now on sale today</a>
        </body></html>
        """
        soup = BeautifulSoup(html_str, "html.parser")
        links = df.find_deal_links(soup, "https://www.hotukdeals.com/tag/laptop")
        urls = {link["url"] for link in links}
        self.assertIn("https://www.hotukdeals.com/deals/laptop-deal-123", urls)
        self.assertIn("https://www.hotukdeals.com/deals/tv-deal-456", urls)
        # Exact duplicate href collapses to one entry; the non-"/deals/"
        # vote link is skipped entirely.
        self.assertEqual(len(links), 2)

    def test_skips_icon_only_short_links(self):
        html_str = '<a href="/deals/x-1">up</a>'
        soup = BeautifulSoup(html_str, "html.parser")
        links = df.find_deal_links(soup, "https://www.hotukdeals.com/tag/laptop")
        self.assertEqual(links, [])


class LowTrustRetailerTests(unittest.TestCase):
    """Regression coverage for a live scam-bait case: "Nintendo Switch 2
    Gaming Console... @ UK Tech Authorized Store" at £20 via AliExpress -
    a brand-new, hard-to-get console at a throwaway price from a
    marketplace with essentially no seller vetting, the textbook shape of
    a counterfeit/non-delivery listing rather than a hidden gem."""

    def test_matches_on_retailer_name(self):
        self.assertTrue(df.is_low_trust_retailer("AliExpress", "https://example.com/x"))

    def test_matches_on_url_when_name_is_missing(self):
        self.assertTrue(df.is_low_trust_retailer(None, "https://www.aliexpress.com/item/12345.html"))

    def test_case_insensitive(self):
        self.assertTrue(df.is_low_trust_retailer("aliexpress", None))

    def test_other_low_trust_marketplaces(self):
        for name in ("Wish.com", "Temu", "DHgate", "Alibaba"):
            self.assertTrue(df.is_low_trust_retailer(name, None), f"{name} should be flagged")

    def test_legitimate_retailer_not_flagged(self):
        self.assertFalse(df.is_low_trust_retailer("Currys", "https://www.currys.co.uk/x"))
        self.assertFalse(df.is_low_trust_retailer(None, None))


class ResolveRetailerLinkStatusTests(unittest.TestCase):
    """Regression test for a live bug: a gem's retailer link resolved
    cleanly (no exception) to uswitch.com/404 - the redirect itself
    succeeded, it just landed on a dead page, and the old code never
    checked the final response's status before treating it as a good
    link."""

    def test_non_2xx_final_page_is_rejected(self):
        deal_page = mock.Mock(text='"merchantName":"Uswitch","linkCloakedItemMainButton":"https:\\/\\/hotukdeals.com\\/visit\\/1"')
        deal_page.raise_for_status = mock.Mock()
        broken_redirect = mock.Mock(status_code=404, url="https://www.uswitch.com/404", ok=False)

        with mock.patch.object(df.requests, "get", side_effect=[deal_page, broken_redirect]):
            retailer_url, retailer_name = df.resolve_retailer_link("https://www.hotukdeals.com/deals/x")

        self.assertIsNone(retailer_url)
        self.assertEqual(retailer_name, "Uswitch")

    def test_bot_blocked_retailer_link_is_kept(self):
        # Currys answers scripts with 403 on pages that open fine in a browser.
        deal_page = mock.Mock(text='"merchantName":"Currys","linkCloakedItemMainButton":"https:\\/\\/hotukdeals.com\\/visit\\/1"')
        blocked = mock.Mock(status_code=403, url="https://www.currys.co.uk/product/1", ok=False)
        with mock.patch.object(df.requests, "get", side_effect=[deal_page, blocked]):
            self.assertEqual(df.resolve_retailer_link("https://www.hotukdeals.com/deals/x"),
                             ("https://www.currys.co.uk/product/1", "Currys"))

    def test_shop_too_slow_to_answer_is_still_linked(self):
        deal_page = mock.Mock(text='"merchantName":"John Lewis","linkCloakedItemMainButton":"https:\\/\\/hotukdeals.com\\/visit\\/1"')
        for slow_url, expected in [("https://www.johnlewis.com/mixer", "https://www.johnlewis.com/mixer"),
                                   ("https://www.hotukdeals.com/visit/1", None)]:
            timeout = df.requests.ReadTimeout("slow", request=mock.Mock(url=slow_url))
            with mock.patch.object(df.requests, "get", side_effect=[deal_page, timeout]), redirect_stdout(io.StringIO()):
                self.assertEqual(df.resolve_retailer_link("https://www.hotukdeals.com/deals/x"), (expected, "John Lewis"))

    def test_2xx_final_page_is_accepted(self):
        deal_page = mock.Mock(text='"merchantName":"Currys","linkCloakedItemMainButton":"https:\\/\\/hotukdeals.com\\/visit\\/1"')
        deal_page.raise_for_status = mock.Mock()
        good_redirect = mock.Mock(status_code=200, url="https://www.currys.co.uk/product/1", ok=True)

        with mock.patch.object(df.requests, "get", side_effect=[deal_page, good_redirect]):
            retailer_url, retailer_name = df.resolve_retailer_link("https://www.hotukdeals.com/deals/x")

        self.assertEqual(retailer_url, "https://www.currys.co.uk/product/1")
        self.assertEqual(retailer_name, "Currys")


class DebugTemperatureMarkupTests(unittest.TestCase):
    """The DEBUG_TEMPERATURE diagnostic must never affect normal runs (only
    ever print) and must actually stay silent unless explicitly enabled,
    since it's meant to be opt-in only for the one-off "why isn't
    TEMPERATURE_RE matching" investigation."""

    def setUp(self):
        self._old_env = os.environ.pop("DEBUG_TEMPERATURE", None)

    def tearDown(self):
        if self._old_env is not None:
            os.environ["DEBUG_TEMPERATURE"] = self._old_env
        else:
            os.environ.pop("DEBUG_TEMPERATURE", None)

    def test_silent_by_default(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            df.debug_temperature_markup("<div>748&deg; deal <span>x</span></div>")
        self.assertEqual(buf.getvalue(), "")

    def test_reports_count_and_snippets_when_enabled(self):
        os.environ["DEBUG_TEMPERATURE"] = "1"
        buf = io.StringIO()
        with redirect_stdout(buf):
            df.debug_temperature_markup("<span class=\"vote-count\">748°</span>")
        output = buf.getvalue()
        self.assertIn("contains 1 '°'", output)
        self.assertIn("vote-count", output)

    def test_reports_when_no_degree_symbol_present(self):
        os.environ["DEBUG_TEMPERATURE"] = "1"
        buf = io.StringIO()
        with redirect_stdout(buf):
            df.debug_temperature_markup("<div>no heat score markup here</div>")
        self.assertIn("No '°' anywhere", buf.getvalue())


class RetailerPriceBudgetTests(unittest.TestCase):
    """Regression coverage for the run-wide retailer-price-check budget:
    added after a real run (38 gems across newly-broadened categories)
    took 4+ minutes, almost entirely sequential per-gem browser launches.
    A gem beyond the budget must still be found/flagged/emailed — only the
    extra retailer-price check is skipped."""

    def _category(self):
        return {
            "name": "Budget Test", "source_url": "https://www.hotukdeals.com/tag/test",
            "include_keywords": [], "exclude_keywords": [],
            "max_price": 999, "min_discount_percent": 101,
            "min_temperature": 999999, "currency": "£",
        }

    def _fake_response(self, n):
        html_str = "".join(
            f'<a href="/deals/gem-{i}">A cheap gem listing title now £{i + 1}.00 long enough {i}</a>'
            for i in range(n)
        )
        resp = mock.Mock(text=f"<html><body>{html_str}</body></html>")
        resp.raise_for_status = mock.Mock()
        return resp

    def test_gems_beyond_budget_still_flagged_without_price_check(self):
        state, all_gems = {}, []
        budget = {"remaining": 1}
        with mock.patch.object(df.requests, "get", return_value=self._fake_response(3)), \
             mock.patch.object(df, "resolve_retailer_link", return_value=("https://retailer.example/x", "Retailer")), \
             mock.patch.object(df, "get_retailer_price", return_value=(50.0, "playwright")) as mock_get_price:
            df.process_category(self._category(), state, all_gems, budget)

        self.assertEqual(len(all_gems), 3, "all 3 gems should still be found and flagged")
        self.assertEqual(mock_get_price.call_count, 1, "only the budgeted gem should trigger a price check")
        self.assertEqual(budget["remaining"], 0)
        self.assertIsNotNone(all_gems[0]["shop_price"])
        self.assertIsNone(all_gems[1]["shop_price"])
        self.assertIsNone(all_gems[2]["shop_price"])

    def test_zero_budget_skips_every_price_check(self):
        state, all_gems = {}, []
        budget = {"remaining": 0}
        with mock.patch.object(df.requests, "get", return_value=self._fake_response(2)), \
             mock.patch.object(df, "resolve_retailer_link", return_value=("https://retailer.example/x", "Retailer")), \
             mock.patch.object(df, "get_retailer_price") as mock_get_price:
            df.process_category(self._category(), state, all_gems, budget)

        self.assertEqual(len(all_gems), 2)
        mock_get_price.assert_not_called()

    def test_budget_shared_across_categories(self):
        # main() creates one budget dict and threads it through every
        # process_category call — this confirms the dict-based sharing
        # actually decrements across two separate calls, not per-category.
        state, all_gems = {}, []
        budget = {"remaining": 1}
        with mock.patch.object(df.requests, "get", return_value=self._fake_response(1)), \
             mock.patch.object(df, "resolve_retailer_link", return_value=("https://retailer.example/x", "Retailer")), \
             mock.patch.object(df, "get_retailer_price", return_value=(50.0, "playwright")) as mock_get_price:
            df.process_category(self._category(), state, all_gems, budget)
            df.process_category(dict(self._category(), name="Budget Test 2"), state, all_gems, budget)

        self.assertEqual(mock_get_price.call_count, 1, "budget should be exhausted after the first category")
        self.assertEqual(budget["remaining"], 0)


class SeenUrlsOrderingTests(unittest.TestCase):
    """Regression test for the seen_urls trimming bug: the old code kept
    `list(seen)[-MAX_SEEN_PER_CATEGORY:]` where `seen` was a set, and set
    iteration order isn't insertion order, so that trim evicted an
    effectively arbitrary selection rather than the oldest entries. This
    drives process_category end-to-end (mocking the network) to confirm the
    fix: after processing more URLs than the cap, the state that survives is
    exactly the most-recently-seen ones, in order."""

    def test_trimming_keeps_most_recently_seen_urls_in_order(self):
        old_cap = df.MAX_SEEN_PER_CATEGORY
        df.MAX_SEEN_PER_CATEGORY = 3
        try:
            pre_existing = ["https://www.hotukdeals.com/deals/old-1",
                             "https://www.hotukdeals.com/deals/old-2"]
            state = {"Test Category": {"seen_urls": list(pre_existing)}}
            category = {
                "name": "Test Category",
                "source_url": "https://www.hotukdeals.com/tag/test",
                "include_keywords": [], "exclude_keywords": [],
                "max_price": 0, "min_discount_percent": 101,
                "min_temperature": 999999, "currency": "£",
            }
            html_str = "".join(
                f'<a href="/deals/new-{i}">A new listing title long enough to pass the length check {i}</a>'
                for i in range(4)
            )
            fake_response = mock.Mock(text=f"<html><body>{html_str}</body></html>")
            fake_response.raise_for_status = mock.Mock()

            with mock.patch.object(df.requests, "get", return_value=fake_response):
                df.process_category(category, state, all_gems=[],
                                     retailer_price_budget={"remaining": df.MAX_RETAILER_PRICE_CHECKS_PER_RUN})

            # Cap is 3: the 2 pre-existing plus 4 new = 6 candidates, so only
            # the 3 most recently appended should remain, in append order.
            self.assertEqual(
                state["Test Category"]["seen_urls"],
                ["https://www.hotukdeals.com/deals/new-1",
                 "https://www.hotukdeals.com/deals/new-2",
                 "https://www.hotukdeals.com/deals/new-3"],
            )
        finally:
            df.MAX_SEEN_PER_CATEGORY = old_cap


def _card(thread_id=1, **overrides):
    thread = {"threadId": str(thread_id), "titleSlug": f"deal-{thread_id}", "title": "ThinkPad 16GB 512GB Ryzen 7",
              "type": "Deal", "price": 350, "nextBestPrice": None, "temperature": 120.6,
              "isExpired": False, "listCardDescription": ""}
    thread.update(overrides)
    data = json.dumps({"name": "ThreadMainListItemNormalizer", "props": {"thread": thread}})
    return f'<div data-vue3="{html.escape(data)}"></div>'


def _scan(page, category, state=None):
    gems, state = [], {} if state is None else state
    with mock.patch.object(df.requests, "get", return_value=mock.Mock(text=page)), \
            mock.patch.object(df, "resolve_retailer_link", return_value=(None, None)), \
            redirect_stdout(io.StringIO()):
        health = df.process_category(category, state, gems, {"remaining": 0})
    return gems, state, health


class EmbeddedThreadTests(unittest.TestCase):
    """The data-vue3 card format hotukdeals moved to in late 2026."""

    def test_reads_card(self):
        page = _card(5, nextBestPrice=500) + '<div data-vue3="not json"></div>' + '<div data-vue3="{}"></div>'
        deals = df.extract_threads(BeautifulSoup(page, "html.parser"))
        self.assertEqual(len(deals), 1)
        self.assertEqual(deals[0]["url"], "https://www.hotukdeals.com/deals/deal-5-5")
        self.assertEqual((deals[0]["price"], deals[0]["original_price"]), (350, 500))

    def test_zero_price_is_unknown_and_discussions_skipped(self):
        page = _card(1, price=0) + _card(2, type="Discussion")
        deals = df.extract_threads(BeautifulSoup(page, "html.parser"))
        self.assertEqual([d["price"] for d in deals], [None])

    def test_expired_not_flagged_but_counts_for_health(self):
        gems, state, health = _scan(_card(1, isExpired=True), _live_category("Laptop for Dad"))
        self.assertEqual(gems, [])
        self.assertEqual(health["listings_found"], 1)
        self.assertEqual(state["Laptop for Dad"]["sent_urls"], [])

    def test_category_is_capped_to_hottest(self):
        page = "".join(_card(i, temperature=i) for i in range(1, 11))
        gems, _, _ = _scan(page, {"name": "X", "source_url": "u", "max_price": 999, "max_gems": 2, "currency": "£"})
        self.assertEqual([g["temperature"] for g in gems], [10, 9])


class DadCategoryTests(unittest.TestCase):
    def test_laptop_budget_and_ram_are_hard_limits(self):
        page = (_card(1, title="ThinkPad 16GB 256GB i5-1245U")
                + _card(2, title="ThinkPad 16GB 1TB i7-1265U", price=399)
                + _card(3, title="Zenbook 16GB 1TB Ultra 7", price=401, temperature=5000, nextBestPrice=2000)
                + _card(4, title="Vivobook 8GB 512GB Snapdragon X")
                + _card(5, title="Laptop 16GB stand", price=20))
        gems, _, _ = _scan(page, _live_category("Laptop for Dad"))
        self.assertEqual([g["title"][-8:] for g in gems], ["i7-1265U", "i5-1245U"])

    def test_small_iphones_only(self):
        page = (_card(1, title="Apple iPhone 13 Mini 128GB Refurbished", price=210)
                + _card(2, title="Apple iPhone 15 128GB", price=250)
                + _card(3, title="iPhone 13 Mini Silicone", price=9)
                + _card(4, title="iPhone 13 Mini 256GB", price=340))
        gems, _, _ = _scan(page, _live_category("Small iPhone for Dad"))
        self.assertEqual([g["price"] for g in gems], [210])


class ClosestOverBudgetTests(unittest.TestCase):
    """The near miss shown when a pinned search finds nothing in budget."""

    def _closest(self, *cards):
        _, _, health = _scan("".join(cards), _live_category("Laptop for Dad"))
        return health["closest"]

    def test_cheapest_near_miss_that_meets_the_spec(self):
        closest = self._closest(
            _card(1, title="ThinkPad 16GB 512GB i5-1245U", price=460),
            _card(2, title="IdeaPad 16GB 256GB Snapdragon X", price=419.98),
            _card(3, title="Vivobook 8GB 512GB i5-1335U", price=405),
            _card(4, title="Zenbook 16GB 1TB Ultra 5", price=410, isExpired=True),
        )
        self.assertEqual(closest["price"], 419.98)

    def test_far_over_budget_is_not_close(self):
        self.assertIsNone(self._closest(_card(1, title="MacBook 16GB 512GB M5", price=999)))

    def test_not_shown_alongside_a_real_match(self):
        self.assertIsNone(self._closest(
            _card(1, title="ThinkPad 16GB 512GB i5-1245U", price=350),
            _card(2, title="IdeaPad 16GB 256GB Snapdragon X", price=419.98)))


class PinnedSearchMemoryTests(unittest.TestCase):
    LAPTOP = "ThinkPad 16GB 512GB i5-1245U"

    def test_price_drop_into_budget_is_found(self):
        category = _live_category("Laptop for Dad")
        gems, state, _ = _scan(_card(1, title=self.LAPTOP, price=419.98), category)
        self.assertEqual(gems, [])
        gems, _, _ = _scan(_card(1, title=self.LAPTOP, price=399), category, state)
        self.assertEqual([g["price"] for g in gems], [399])

    def test_over_budget_deal_seen_before_this_change_is_found_too(self):
        # What the state file really held: the £419.98 IdeaPad, already "seen".
        state = {"Laptop for Dad": {"seen_urls": ["https://www.hotukdeals.com/deals/deal-1-1"]}}
        gems, state, _ = _scan(_card(1, title=self.LAPTOP, price=399), _live_category("Laptop for Dad"), state)
        self.assertEqual(len(gems), 1)
        self.assertNotIn("seen_urls", state["Laptop for Dad"])

    def test_match_is_sent_once_then_reported_as_still_there_until_it_ends(self):
        category = _live_category("Laptop for Dad")
        _, state, _ = _scan(_card(1, title=self.LAPTOP), category)
        gems, state, health = _scan(_card(1, title=self.LAPTOP), category, state)
        self.assertEqual(gems, [])
        self.assertEqual(health["still_live"]["price"], 350)
        _, _, health = _scan(_card(1, title=self.LAPTOP, isExpired=True), category, state)
        self.assertIsNone(health["still_live"])

    def test_other_categories_still_remember_everything_they_look_at(self):
        category = {"name": "X", "source_url": "u", "max_price": 10, "currency": "£"}
        _, state, _ = _scan(_card(1, price=50), category)
        self.assertEqual(state["X"]["seen_urls"], ["https://www.hotukdeals.com/deals/deal-1-1"])


class PickItemTests(unittest.TestCase):
    """Posts listing several products. All real titles."""
    KEYWORDS = ["iphone 13 mini", "iphone 12 mini", "iphone se"]

    def _pick(self, title, price):
        item = df.pick_item({"title": title, "price": price, "photo": "of the main product"}, self.KEYWORDS)
        return item["title"], item["price"], bool(item.get("one_of_several"))

    def test_takes_the_part_and_price_that_match(self):
        self.assertEqual(self._pick("Samsung Galaxy Z Fold6 AI Smartphone, Unlocked Android Smartphone, 256GB (Used Good) "
                                    "/ iPhone SE 5G £79 (No need to top up)", 479),
                         ("iPhone SE 5G (No need to top up)", 79, True))
        self.assertEqual(self._pick("Apple iPhone 13 128GB 5G (Used Good) | iPhone 12 Mini 64GB £109 / 128GB £119 | "
                                    "iPhone 16 Pro £509", 179), ("iPhone 12 Mini 64GB", 109, True))

    def test_leaves_other_posts_alone(self):
        for title in ("Apple iPhone 13 Mini 128GB Used Good Smartphone / iPhone 13 £189 No Need For Top Up",
                      "Apple iPhone 15 128GB / 256GB £349", "iPhone 15 £299 / iPhone 13 mini from giffgaff"):
            self.assertEqual(self._pick(title, 149), (title, 149, False))

    def test_the_iphone_se_that_was_missed(self):
        title = "Samsung Galaxy Z Fold6, 256GB (Used Good) / iPhone SE 5G £79 (No need to top up)"
        with mock.patch.object(df, "resolve_retailer_link") as resolve:
            page = _card(1, title=title, price=479, merchant={"merchantName": "giffgaff"})
            gems, state = [], {}
            with mock.patch.object(df.requests, "get", return_value=mock.Mock(text=page)), redirect_stdout(io.StringIO()):
                df.process_category(_live_category("Small iPhone for Dad"), state, gems, {"remaining": 5})
        resolve.assert_not_called()  # the post's shop link is for the Samsung
        self.assertEqual([(g["price"], g["retailer_name"], g["retailer_resolved"]) for g in gems], [(79, "giffgaff", False)])


class DealDataForEmailTests(unittest.TestCase):
    def _deal(self, **overrides):
        return df.extract_threads(BeautifulSoup(_card(7, **overrides), "html.parser"))[0]

    def test_photo_code_shop_and_date(self):
        deal = self._deal(merchant={"merchantName": "Argos"}, publishedAt=1796511404, voucherCode="SAVE10",
                          mainImage={"path": "threads/raw/ab", "name": "7_1", "width": 512, "height": 256})
        self.assertEqual((deal["merchant"], deal["posted_at"], deal["voucher_code"]), ("Argos", 1796511404, "SAVE10"))
        self.assertEqual(deal["photo"]["url"],
                         "https://images.hotukdeals.com/threads/raw/ab/7_1/re/768x768/qt/60/7_1.jpg")

    def test_hidden_code_is_mentioned_but_not_revealed(self):
        deal = self._deal(voucherCode="SECRET", isVoucherCodeHidden=True)
        self.assertEqual((deal["voucher_code"], deal["needs_code"]), (None, True))

    def test_missing_extras_are_fine(self):
        deal = self._deal(merchant=None, mainImage=None)
        self.assertEqual((deal["merchant"], deal["photo"], deal["needs_code"]), (None, None, False))


class FetchPhotosTests(unittest.TestCase):
    def test_failures_and_non_photos_are_skipped(self):
        def get(url, **kwargs):
            if url == "broken":
                raise df.requests.ConnectionError("no")
            return mock.Mock(content={"ok": b"\xff\xd8jpeg", "html": b"<html>", "huge": b"\xff\xd8" * 300_000}[url])
        gems = [{"photo": {"url": u}} for u in ("ok", "broken", "html", "huge")] + [{"photo": None}]
        with mock.patch.object(df.requests, "get", side_effect=get), redirect_stdout(io.StringIO()):
            self.assertEqual(df.fetch_photos(gems), {"ok": b"\xff\xd8jpeg"})


class LaptopSpecTests(unittest.TestCase):
    def test_real_titles(self):
        for title, ram, storage in [
            ("Lenovo IdeaPad Slim 3, Snapdragon X, 16GB RAM, 256GB SSD, 15.3 inch", 16, 256),
            ("Asus Vivobook Core 5 210H RTX5050 8GB 16GB DDR5 512GB 144Hz", 16, 512),
            ("ASUS 14 Chromebook MediaTek Kompanio, 4GB RAM, 64GB", 4, None),
            ("LG Gram Core Ultra X7 358H, 32GB, 512GB, 1.2kg", 32, 512),
            ("Acer Nitro V16 Ryzen AI 7 16GB 1TB RTX 5070", 16, 1024),
            ("Apple MacBook Air M5 chip 512GB 16gb ram", 16, 512),
        ]:
            with self.subTest(title=title):
                specs = df.parse_laptop_specs(title)
                self.assertEqual((specs["ram_gb"], specs["storage_gb"]), (ram, storage))

    def test_newer_cpu_scores_higher(self):
        score = lambda t: df.parse_laptop_specs(t)["cpu_score"]
        self.assertGreater(score("Ryzen 7 PRO 6850U"), score("Ryzen 5 5500U"))
        self.assertGreater(score("Core i5-1245U"), score("Core i5 8350U"))


class DigestScheduleTests(unittest.TestCase):
    """The full email every 2 days, however late GitHub starts its runs."""

    def _days_sent(self, starts):
        """`starts` is the hour each day's morning run began (None: missed).
        An in-between run also happens at 8pm every day."""
        state, sent = {}, []
        for day, hour in enumerate(starts):
            for hour, morning in ((hour, True), (20, False)):
                if hour is None:
                    continue
                now = datetime(2027, 1, 1, tzinfo=timezone.utc) + timedelta(days=day, hours=hour)
                if df.digest_due(state, morning, now):
                    sent.append((day, "morning" if morning else "evening"))
                    state["_digest"] = {"last_sent": now.isoformat()}
        return sent

    def test_every_other_morning(self):
        self.assertEqual(self._days_sent([6] * 7), [(d, "morning") for d in (0, 2, 4, 6)])

    def test_late_starts_do_not_shift_it(self):
        self.assertEqual(self._days_sent([6, 14, 7, 6, 15, 9, 6]), [(d, "morning") for d in (0, 2, 4, 6)])

    def test_missed_morning_is_made_up_the_same_day(self):
        # Then back to mornings, two and a bit days later rather than one and a bit.
        self.assertEqual(self._days_sent([6, 6, None, 6, 6, 6]), [(0, "morning"), (2, "evening"), (5, "morning")])

    def test_state_from_before_digests_were_recorded(self):
        state = {"TVs": {"last_checked": "2026-12-24T22:55:06+00:00"}, "Gaming": {"last_checked": "2026-12-25T01:00:03+00:00"}}
        self.assertEqual(df.last_digest(state).isoformat(), "2026-12-25T01:00:03+00:00")


class AlertRunTests(unittest.TestCase):
    """The runs between digests: pinned searches only, and quiet without a match."""
    CATEGORIES = [{"name": "Laptop for Dad", "pinned": True}, {"name": "TVs"}]

    def _run(self, matches=0, sent=True, event="schedule", hours_ago=5):
        digest_at = (datetime.now(timezone.utc) - timedelta(hours=hours_ago)).isoformat()
        state = {"TVs": {"last_checked": digest_at}}

        def scan(category, state, gems, budget):
            state.setdefault(category["name"], {})["last_checked"] = datetime.now(timezone.utc).isoformat()
            gems.extend([{"category": category["name"]}] * (matches if category.get("pinned") else 0))
            return {"name": category["name"], "fetch_ok": True, "listings_found": 9}

        with mock.patch.dict(os.environ, {"GITHUB_EVENT_NAME": event, "MORNING_RUN": ""}), \
                mock.patch.object(df, "load_json", side_effect=[self.CATEGORIES, state]), \
                mock.patch.object(df, "process_category", side_effect=scan) as scans, \
                mock.patch.object(df, "send_alert_email", return_value=sent) as alert, \
                mock.patch.object(df, "send_digest_email", return_value=sent) as digest, \
                mock.patch.object(df, "send_status_ping") as ping, mock.patch.object(df, "save_json") as save, \
                redirect_stdout(io.StringIO()):
            result = df.main()
        self.assertEqual(state.get("_digest", {}).get("last_sent") == digest_at, event == "schedule" and hours_ago < 60)
        return {"exit": result, "scanned": [c.args[0]["name"] for c in scans.call_args_list], "alerts": alert.call_count,
                "digests": digest.call_count, "pings": ping.call_count, "saved": save.called}

    def test_no_match_means_no_email(self):
        self.assertEqual(self._run(), {"exit": None, "scanned": ["Laptop for Dad"], "alerts": 0, "digests": 0,
                                       "pings": 0, "saved": True})

    def test_match_sends_one_alert(self):
        run = self._run(matches=2)
        self.assertEqual((run["alerts"], run["digests"], run["saved"]), (1, 0, True))

    def test_failed_alert_is_retried_next_time(self):
        run = self._run(matches=1, sent=False)
        self.assertEqual((run["exit"], run["saved"]), (1, False))

    def test_overdue_digest_is_sent_by_any_run(self):
        run = self._run(hours_ago=61)
        self.assertEqual((run["scanned"], run["pings"]), (["Laptop for Dad", "TVs"], 1))

    def test_run_started_by_hand_always_sends_the_full_email(self):
        run = self._run(event="workflow_dispatch")
        self.assertEqual((run["scanned"], run["pings"], run["alerts"]), (["Laptop for Dad", "TVs"], 1, 0))


class DigestFailureTests(unittest.TestCase):
    def _run(self, sent):
        def fake(category, state, gems, budget):
            gems.append({"category": "X"})
            return {"name": "X", "source_url": "u", "fetch_ok": True, "listings_found": 9, "detail": None}
        with mock.patch.object(df, "load_json", side_effect=[[{"name": "X"}], {}]), \
                mock.patch.object(df, "process_category", side_effect=fake), \
                mock.patch.object(df, "send_digest_email", return_value=sent), \
                mock.patch.object(df, "save_json") as save, redirect_stdout(io.StringIO()):
            return df.main(), save.called

    def test_failed_email_does_not_mark_deals_seen(self):
        self.assertEqual(self._run(False), (1, False))

    def test_sent_email_saves_state(self):
        self.assertEqual(self._run(True), (None, True))


if __name__ == "__main__":
    unittest.main()
