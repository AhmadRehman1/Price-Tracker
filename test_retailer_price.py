#!/usr/bin/env python3
"""
Tests for retailer_price.py's price-extraction logic. Like
test_deal_finder.py, these are built from hand-crafted HTML fixtures
modelling real-world structured-data patterns (schema.org JSON-LD variants,
Open Graph tags), not captured live retailer pages — this project's dev
environment has no outbound access to Currys/Argos/AO.com etc. to capture
any. They guard the extraction logic itself against regressions; they
cannot and do not confirm any specific retailer's real page matches one of
these patterns. Browser-launch/rendering (fetch_retailer_page_html) isn't
covered here for the same reason test_deal_finder.py doesn't unit-test live
HTTP calls — see the README's "Retailer price verification" section for
how that gets checked instead (a real Actions run's log).

Run with:  python -m unittest test_retailer_price.py -v
"""

import unittest

import retailer_price as rp


class ToFloatSanityTests(unittest.TestCase):
    """Regression test for a live bug: a resolved retailer link that landed
    on a broken/generic page (Harvey Norman's homepage with a stray
    ?variant= query param, not a real product page) still matched the
    markup heuristic against something unrelated and reported "£0.00" as a
    real price. No real product costs £0 or less, so this must be treated
    as "nothing found," not trusted."""

    def test_zero_is_rejected(self):
        html = '<div class="price">£0.00</div>'
        self.assertIsNone(rp.extract_price_from_markup_heuristic(html))

    def test_negative_is_rejected(self):
        # Shouldn't occur via the £-anchored regex, but _to_float is a
        # shared chokepoint — belt and braces against any future caller.
        self.assertIsNone(rp._to_float("-5.00"))

    def test_positive_still_accepted(self):
        html = '<div class="price">£19.99</div>'
        self.assertEqual(rp.extract_price_from_markup_heuristic(html), 19.99)

    def test_zero_in_json_ld_falls_through_to_opengraph(self):
        html = (
            '<script type="application/ld+json">{"@type":"Product","offers":{"price":"0"}}</script>'
            '<meta property="og:price:amount" content="45.00">'
        )
        self.assertEqual(rp.extract_retailer_price(html), 45.00)


class JsonLdExtractionTests(unittest.TestCase):
    def test_bare_product_with_dict_offer(self):
        html = '''
        <script type="application/ld+json">
        {"@context":"https://schema.org","@type":"Product","name":"Laptop",
         "offers":{"@type":"Offer","price":"379.99","priceCurrency":"GBP"}}
        </script>
        '''
        self.assertEqual(rp.extract_price_from_json_ld(html), 379.99)

    def test_graph_wrapper_with_multiple_types(self):
        html = '''
        <script type="application/ld+json">
        {"@graph":[
          {"@type":"BreadcrumbList","itemListElement":[]},
          {"@type":"Product","name":"Air Fryer","offers":{"@type":"Offer","price":"64.99"}}
        ]}
        </script>
        '''
        self.assertEqual(rp.extract_price_from_json_ld(html), 64.99)

    def test_offers_as_a_list(self):
        html = '''
        <script type="application/ld+json">
        {"@type":"Product","offers":[{"@type":"Offer","price":"429.00"},{"@type":"Offer","price":"459.00"}]}
        </script>
        '''
        self.assertEqual(rp.extract_price_from_json_ld(html), 429.00)

    def test_type_as_a_list_of_strings(self):
        html = '''
        <script type="application/ld+json">
        {"@type":["Product","SomeOtherType"],"offers":{"price":"12.99"}}
        </script>
        '''
        self.assertEqual(rp.extract_price_from_json_ld(html), 12.99)

    def test_low_price_used_when_no_price_field(self):
        html = '''
        <script type="application/ld+json">
        {"@type":"Product","offers":{"lowPrice":"19.99","highPrice":"29.99"}}
        </script>
        '''
        self.assertEqual(rp.extract_price_from_json_ld(html), 19.99)

    def test_malformed_json_does_not_raise(self):
        html = '<script type="application/ld+json">{not valid json,,,</script>'
        self.assertIsNone(rp.extract_price_from_json_ld(html))

    def test_non_product_type_ignored(self):
        html = '''
        <script type="application/ld+json">
        {"@type":"Organization","name":"Some Retailer"}
        </script>
        '''
        self.assertIsNone(rp.extract_price_from_json_ld(html))

    def test_multiple_script_blocks_first_valid_wins(self):
        html = '''
        <script type="application/ld+json">{"@type":"WebSite"}</script>
        <script type="application/ld+json">{"@type":"Product","offers":{"price":"55.00"}}</script>
        '''
        self.assertEqual(rp.extract_price_from_json_ld(html), 55.00)


class OpenGraphExtractionTests(unittest.TestCase):
    def test_product_price_amount(self):
        html = '<meta property="product:price:amount" content="549.99">'
        self.assertEqual(rp.extract_price_from_opengraph(html), 549.99)

    def test_og_price_amount_variant(self):
        html = '<meta property="og:price:amount" content="12.50">'
        self.assertEqual(rp.extract_price_from_opengraph(html), 12.50)

    def test_absent_returns_none(self):
        self.assertIsNone(rp.extract_price_from_opengraph("<html></html>"))


class MarkupHeuristicExtractionTests(unittest.TestCase):
    def test_price_class_attribute(self):
        html = '<div class="product-price-current">£34.50</div>'
        self.assertEqual(rp.extract_price_from_markup_heuristic(html), 34.50)

    def test_price_id_attribute(self):
        html = '<span id="current-price">£129.00</span>'
        self.assertEqual(rp.extract_price_from_markup_heuristic(html), 129.00)

    def test_absent_returns_none(self):
        self.assertIsNone(rp.extract_price_from_markup_heuristic("<html>no price here</html>"))


class FullPipelinePriorityTests(unittest.TestCase):
    """extract_retailer_price must prefer JSON-LD > Open Graph > heuristic,
    in that reliability order, when more than one is present."""

    def test_json_ld_wins_over_opengraph(self):
        html = (
            '<meta property="product:price:amount" content="999.99">'
            '<script type="application/ld+json">{"@type":"Product","offers":{"price":"111.11"}}</script>'
        )
        self.assertEqual(rp.extract_retailer_price(html), 111.11)

    def test_opengraph_used_when_no_json_ld(self):
        html = '<meta property="product:price:amount" content="76.20">'
        self.assertEqual(rp.extract_retailer_price(html), 76.20)

    def test_heuristic_used_as_last_resort(self):
        html = '<div class="price">£8.99</div>'
        self.assertEqual(rp.extract_retailer_price(html), 8.99)

    def test_malformed_json_ld_falls_through_to_opengraph(self):
        html = (
            '<script type="application/ld+json">{broken,,,</script>'
            '<meta property="og:price:amount" content="99.99">'
        )
        self.assertEqual(rp.extract_retailer_price(html), 99.99)

    def test_nothing_extractable_returns_none(self):
        self.assertIsNone(rp.extract_retailer_price("<html><body>no price data</body></html>"))


class CompareToRetailerPriceTests(unittest.TestCase):
    def test_matching_price_confirmed(self):
        note = rp.compare_to_retailer_price(379.99, 379.99)
        self.assertIn("confirmed", note)

    def test_within_tolerance_still_confirmed(self):
        # 2% difference should be absorbed as rounding/VAT-display noise.
        note = rp.compare_to_retailer_price(100.00, 101.50)
        self.assertIn("confirmed", note)

    def test_retailer_price_higher_flagged(self):
        note = rp.compare_to_retailer_price(379.99, 429.99)
        self.assertIn("higher", note)
        self.assertIn("429.99", note)

    def test_retailer_price_lower_noted_positively(self):
        note = rp.compare_to_retailer_price(379.99, 349.99)
        self.assertIn("lower", note)

    def test_missing_either_price_returns_none(self):
        self.assertIsNone(rp.compare_to_retailer_price(None, 379.99))
        self.assertIsNone(rp.compare_to_retailer_price(379.99, None))
        self.assertIsNone(rp.compare_to_retailer_price(None, None))


class ScraperApiFallbackTests(unittest.TestCase):
    """fetch_retailer_page_html_via_scraperapi must be a true no-op (no
    network call attempted at all) when SCRAPER_API_KEY isn't configured -
    this is what makes the ScraperAPI fallback genuinely optional rather
    than a silent requirement."""

    def test_skipped_entirely_without_api_key(self):
        import os
        old = os.environ.pop("SCRAPER_API_KEY", None)
        try:
            self.assertIsNone(rp.fetch_retailer_page_html_via_scraperapi("https://example.com"))
        finally:
            if old is not None:
                os.environ["SCRAPER_API_KEY"] = old


if __name__ == "__main__":
    unittest.main()
