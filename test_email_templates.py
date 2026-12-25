#!/usr/bin/env python3
"""
Tests for the emails: what they say, and the mail-app limits that have broken
earlier designs (cut off by Gmail, marked as spam for loading things online).
Run with:  python -m unittest test_email_templates -v
"""

import email
import io
import os
import re
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from email import policy
from unittest import mock

import email_templates as et
import notify

NOW = datetime(2026, 12, 24, 18, 5, tzinfo=timezone.utc)


def _deal(n=1, **overrides):
    deal = {
        "category": "TVs", "currency": "£", "title": f"Telly {n}", "price": 100 + n, "original_price": None,
        "url": f"https://www.hotukdeals.com/deals/telly-{n}", "link_url": f"https://shop.example/{n}",
        "discount_pct": None, "temperature": n, "retailer_name": "Argos", "shop_price": None,
        "posted_at": NOW.timestamp() - 7200, "voucher_code": None, "needs_code": False,
        "photo": {"url": f"photo-{n}", "width": 200, "height": 100},
    }
    return {**deal, **overrides}


def _category(name="TVs", **overrides):
    return {"name": name, "source_url": "https://www.hotukdeals.com/tag/tv", "currency": "£", "pinned": False,
            "max_price": 400, "min_ram_gb": None, "closest": None, "fetch_ok": True, "listings_found": 30, **overrides}


LAPTOP = _category("Laptop for Dad", pinned=True, min_ram_gb=16, listings_found=127)


def _digest(deals, categories, photos=None):
    with redirect_stdout(io.StringIO()):
        return et.digest(deals, categories, photos or {}, NOW)


class MailAppLimitTests(unittest.TestCase):
    def test_worst_case_digest_is_never_cut_off_by_gmail(self):
        names = [f"Category {c}" for c in range(12)]
        deals = [_deal(c * 10 + n, category=name, title="Very long product name indeed " * 5,
                       link_url="https://shop.example/?" + "tracking=1234567890&" * 22)  # 460, the longest seen
                 for c, name in enumerate(names) for n in range(6)]
        message = _digest(deals, [_category(n) for n in names])
        self.assertLess(len(message.html.encode()), 102_000)
        shown = int(re.search(r"72 new deals, best (\d+) shown", message.html).group(1))
        self.assertEqual(shown, message.html.count("° on hotukdeals"))
        self.assertGreater(shown, 20)

    def test_nothing_loads_from_the_internet(self):
        photos = {"photo-1": b"x"}
        for message in (_digest([_deal()], [_category()], photos), et.nothing_new([LAPTOP], {}, NOW),
                        et.problem([("TVs", "broke")], NOW)):
            self.assertNotRegex(message.html, r'src="(?!cid:)|<link|<script|@import|url\(')

    def test_only_photos_on_show_are_attached(self):
        message = _digest([_deal(1), _deal(2)], [_category()], {"photo-1": b"one", "photo-99": b"unused"})
        self.assertEqual(list(message.images.values()), [b"one"])
        self.assertEqual(set(re.findall(r'src="cid:([^"]+)"', message.html)), set(message.images))

    def test_photo_keeps_its_shape(self):
        html = _digest([_deal(1)], [_category()], {"photo-1": b"x"}).html
        self.assertIn('width="72" height="36"', html)
        self.assertIn("padding:18px 0px 18px 0px", html)

    def test_titles_and_links_are_escaped(self):
        message = _digest([_deal(category="A & B", title='<script>alert("hi")</script>', link_url='https://x.example/?a="b"&c=<d>',
                                 retailer_name="B&Q <b>", voucher_code="<i>")], [_category("A & B")])
        self.assertNotIn("<script>", message.html)
        self.assertNotIn("<i>", message.html)
        self.assertIn("https://x.example/?a=&quot;b&quot;&amp;c=&lt;d&gt;", message.html)


class DigestTests(unittest.TestCase):
    def test_pinned_search_with_no_match_says_so_and_shows_the_closest(self):
        closest = _deal(5, title="IdeaPad 16GB", price=419.98, retailer_name="Costco")
        message = _digest([_deal()], [{**LAPTOP, "closest": closest}, _category()])
        for part in (message.html, message.text):
            self.assertIn("Nothing new at £400 or less with 16GB RAM or more. 127 deals checked.", part)
            self.assertIn("£19.98 over budget", part)

    def test_pinned_match_leads_the_subject(self):
        match = _deal(1, category="Laptop for Dad", title="ThinkPad L14 G3, 16GB RAM", price=339.99)
        message = _digest([match, _deal(2, temperature=9000)], [LAPTOP, _category()])
        self.assertEqual(message.subject, "Laptop for Dad: ThinkPad L14 G3 for £339.99, plus 1 more deal")
        self.assertIn("1 new at £400 or less", message.html)

    def test_subject_is_the_hottest_deal_with_a_price(self):
        deals = [_deal(1), _deal(2, title="Air Fryer", price=40, temperature=900), _deal(3, price=None, temperature=5000)]
        self.assertEqual(_digest(deals, [_category()]).subject, "Air Fryer for £40, plus 2 more deals")

    def test_top_picks_are_one_per_category_and_not_repeated_below(self):
        deals = [_deal(n, category="TVs" if n % 2 else "Toys") for n in range(1, 11)]
        message = _digest(deals, [_category("TVs"), _category("Toys")])
        hottest = message.html.split("Hottest deals")[1].split("<h2")[0]
        self.assertEqual(re.findall(r"Telly (\d+)", hottest), ["10", "9"])
        self.assertEqual(message.html.count(">Telly 10<"), 1)

    def test_same_post_in_two_categories_is_shown_once(self):
        message = _digest([_deal(1), _deal(1, category="Toys")], [_category("TVs"), _category("Toys")])
        self.assertIn("1 new deal<br>", message.html)
        self.assertEqual(message.html.count(">Telly 1<"), 1)

    def test_failed_page_is_not_reported_as_quiet(self):
        message = _digest([_deal()], [_category(), _category("Toys"), _category("Gaming", fetch_ok=False)])
        self.assertIn("Nothing new in Toys. Couldn&#x27;t check Gaming this time.", message.html)

    def test_old_layout_deals_without_extras_still_render(self):
        message = _digest([_deal(price=None, temperature=None, photo=None, posted_at=None, retailer_name=None)], [_category()])
        self.assertIn("No price given", message.html)
        self.assertIn("hotukdeals post", message.html)

    def test_voucher_codes(self):
        self.assertIn("SAVE10", _digest([_deal(voucher_code="SAVE10", needs_code=True)], [_category()]).html)
        self.assertIn("Needs a code", _digest([_deal(needs_code=True)], [_category()]).html)


class OtherEmailTests(unittest.TestCase):
    def test_nothing_new(self):
        message = et.nothing_new([LAPTOP, _category("TVs"), _category("Toys")], {}, NOW)
        self.assertIn("187 deals checked", message.html)
        self.assertIn("Laptop for Dad", message.text)
        self.assertIn("Nothing new in TVs or Toys.", message.text)

    def test_problem_links_to_the_run_log(self):
        with mock.patch.dict(os.environ, {"GITHUB_REPOSITORY": "me/deals", "GITHUB_RUN_ID": "42"}):
            message = et.problem([("TVs", "the page didn't load."), ("Shop links", "none worked.")], NOW)
        self.assertEqual(message.subject, "Deal finder problem: TVs, Shop links")
        for part in (message.html, message.text):
            self.assertIn("https://github.com/me/deals/actions/runs/42", part)


class WordingTests(unittest.TestCase):
    def test_money(self):
        self.assertEqual([et.money("£", v) for v in (40, 61.85, 1249.5, 2.0)], ["£40", "£61.85", "£1,249.50", "£2"])

    def test_age(self):
        hour = 3600
        for hours, expected in [(0.5, "just posted"), (1, "1 hour ago"), (30, "1 day ago"), (24 * 13, "13 days ago"),
                                (24 * 30, "4 weeks ago"), (24 * 90, "3 months ago")]:
            self.assertEqual(et.age(NOW.timestamp() - hours * hour, NOW), expected)

    def test_split_real_titles(self):
        for title, expected in [
            ("Grand Theft Auto VI with A3 Poster - PS5 and Xbox Series X|S - Pre-Order",
             ("Grand Theft Auto VI with A3 Poster", "PS5 and Xbox Series X|S - Pre-Order")),
            ("Ninja Foodi 7.6 Litre Air Fryer (AF300UK) - In-store", ("Ninja Foodi 7.6 Litre Air Fryer", "(AF300UK) - In-store")),
            ("Clearance - Men's fashion - Free C&C", ("Clearance - Men's fashion", "Free C&C")),
            ("Grey Scoville 9L Dual Basket Air Fryer", ("Grey Scoville 9L Dual Basket Air Fryer", "")),
        ]:
            with self.subTest(title=title):
                self.assertEqual(et.split_title(title), expected)

    def test_shorten_does_not_stop_on_a_loose_end(self):
        self.assertEqual(et.shorten("Rapid Boil Kettle with Removable Filter", 28), "Rapid Boil Kettle…")
        self.assertEqual(et.shorten("Short enough", 28), "Short enough")

    def test_shop_price_note(self):
        def note(shop, **extra):
            return et.shop_price_note(_deal(price=100.0, shop_price=shop, **extra))
        self.assertEqual(note(101.5), ("Price confirmed on the shop's page", False))
        self.assertEqual(note(130), ("Now £130 on the shop's page", True))
        self.assertEqual(note(90), ("Now £90 on the shop's page", False))
        self.assertEqual(note(120, needs_code=True), ("£120 before the code", False))
        self.assertEqual(note(None), ("", False))
        self.assertEqual(et.shop_price_note(_deal(price=None, shop_price=50)), ("", False))


class FinishedMessageTests(unittest.TestCase):
    """notify.build_message, checked by reading the message back as a mail app would."""

    def _sent(self, message):
        with mock.patch.object(notify, "SMTP_USERNAME", "me@example.com"), \
                mock.patch.object(notify, "ALERT_EMAIL_TO", "you@example.com"):
            raw = notify.build_message(message.subject, message.text, message.html, message.images).as_bytes()
        raw.decode("ascii")  # some mail servers still mangle anything else
        return email.message_from_bytes(raw, policy=policy.default)

    def test_photos_text_and_headers_survive(self):
        photo = b"\xff\xd8" + bytes(range(256))
        built = _digest([_deal(title="Café kettle £5 off")], [_category()], {"photo-1": photo})
        msg = self._sent(built)
        self.assertEqual(msg["From"], "Hidden Gem Deals <me@example.com>")
        self.assertTrue(msg["Date"] and msg["Message-ID"])
        self.assertEqual(msg.get_body(("plain",)).get_content().strip(), built.text.strip())
        self.assertEqual(msg.get_body(("html",)).get_content().strip(), built.html.strip())
        images = [p for p in msg.walk() if p.get_content_type() == "image/jpeg"]
        self.assertEqual([i.get_content() for i in images], [photo])
        self.assertIn(f'src="cid:{images[0]["Content-ID"].strip("<>")}"', built.html)
        self.assertEqual(images[0].get_content_disposition(), "inline")

    def test_line_break_in_a_title_cannot_break_the_subject(self):
        msg = self._sent(et.Message("Deal\r\nBcc: someone@example.com", "text", "<p>hi</p>", {}))
        self.assertEqual(msg["Subject"], "Deal Bcc: someone@example.com")
        self.assertIsNone(msg["Bcc"])


if __name__ == "__main__":
    unittest.main()
