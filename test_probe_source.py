#!/usr/bin/env python3
"""Tests for probe_source.py's pure logic (path-segment extraction). The
probe itself is a live-evidence-gathering tool by design — there's nothing
to unit-test about what a real site's markup contains, only about whether
this tool correctly parses whatever HTML it's given."""

import unittest

from probe_source import extract_path_segment


class ExtractPathSegmentTests(unittest.TestCase):
    def test_relative_path(self):
        self.assertEqual(extract_path_segment("/deals/thing-1", "www.example.com"), "deals")

    def test_absolute_same_site_url(self):
        self.assertEqual(
            extract_path_segment("https://www.example.com/deals/thing-1", "www.example.com"),
            "deals",
        )

    def test_absolute_off_site_url_returns_none(self):
        self.assertIsNone(extract_path_segment("https://other-site.com/deals/thing-1", "www.example.com"))

    def test_fragment_only_returns_none(self):
        self.assertIsNone(extract_path_segment("#comments", "www.example.com"))

    def test_mailto_returns_none(self):
        self.assertIsNone(extract_path_segment("mailto:someone@example.com", "www.example.com"))

    def test_javascript_href_returns_none(self):
        self.assertIsNone(extract_path_segment("javascript:void(0)", "www.example.com"))

    def test_root_path_returns_none(self):
        self.assertIsNone(extract_path_segment("/", "www.example.com"))

    def test_query_string_does_not_affect_segment(self):
        self.assertEqual(extract_path_segment("/deals/thing-1?ref=homepage", "www.example.com"), "deals")


if __name__ == "__main__":
    unittest.main()
