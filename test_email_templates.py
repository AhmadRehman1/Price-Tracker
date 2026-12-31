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

from PIL import Image

import email_templates as et
import notify

NOW = datetime(2026, 12, 24, 18, 5, tzinfo=timezone.utc)
DAY = 24 * 3600


def _photo_bytes():
    out = io.BytesIO()
    Image.new("RGB", (60, 40), (200, 30, 30)).save(out, "JPEG")
    return out.getvalue()


PHOTO = _photo_bytes()


def _deal(n=1, **overrides):
    deal = {
        "category": "TVs", "currency": "£", "title": f"Telly {n}", "price": 100 + n, "original_price": None,
        "url": f"https://www.hotukdeals.com/deals/telly-{n}", "link_url": f"https://shop.example/{n}",
        "discount_pct": None, "temperature": n, "retailer_name": "Argos", "retailer_resolved": True, "shop_price": None,
        "posted_at": NOW.timestamp() - 7200, "voucher_code": None, "needs_code": False,
        "ends_at": None, "delivery": None, "one_of_several": False, "photo": {"url": f"photo-{n}", "width": 60, "height": 40},
    }
    return {**deal, **overrides}


def _category(name="TVs", **overrides):
    return {"name": name, "source_url": "https://www.hotukdeals.com/tag/tv", "currency": "£", "pinned": False,
            "max_price": 400, "min_ram_gb": None, "closest": None, "still_live": None, "fetch_ok": True, "listings_found": 30, **overrides}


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
        message = _digest(deals, [_category(n) for n in names], {d["photo"]["url"]: PHOTO for d in deals})
        self.assertLess(len(message.html.encode()), 102_000)
        shown = int(re.search(r"Here are the best (\d+)\.", message.html).group(1))
        self.assertEqual(shown, message.html.count("° on hotukdeals"))
        self.assertGreater(shown, 20)
        # Photos of the deals that were left out must not be left in.
        self.assertEqual(set(re.findall(r'src="cid:([^"]+)"', message.html)), set(message.images))

    def test_nothing_loads_from_the_internet(self):
        photos = {"photo-1": PHOTO}
        for message in (_digest([_deal()], [_category()], photos), et.nothing_new([LAPTOP], {}, NOW),
                        et.problem([("TVs", "broke")], NOW)):
            self.assertNotRegex(message.html, r'src="(?!cid:)|<link|<script|@import|url\(')

    def test_only_photos_on_show_are_attached(self):
        message = _digest([_deal(1), _deal(2)], [_category()], {"photo-1": PHOTO, "photo-99": PHOTO})
        self.assertEqual(len(message.images), 1)
        self.assertEqual(set(re.findall(r'src="cid:([^"]+)"', message.html)), set(message.images))

    def test_unreadable_photo_still_leaves_a_working_email(self):
        message = _digest([_deal(1), _deal(2)], [_category()], {"photo-1": b"junk", "photo-2": b"junk"})
        self.assertEqual(message.images, {})
        self.assertNotIn("cid:", message.html)
        self.assertIn(">£102<", message.html)

    def test_titles_and_links_are_escaped(self):
        message = _digest([_deal(category="A & B", title='<script>alert("hi")</script>', link_url='https://x.example/?a="b"&c=<d>',
                                 retailer_name="B&Q <b>", voucher_code="<i>")], [_category("A & B")])
        self.assertNotIn("<script>", message.html)
        self.assertNotIn("<i>", message.html)
        self.assertIn("https://x.example/?a=&quot;b&quot;&amp;c=&lt;d&gt;", message.html)


class DigestTests(unittest.TestCase):
    def test_pinned_search_with_no_match_says_so_and_shows_the_closest(self):
        closest = _deal(5, title="IdeaPad 16GB", price=419.98, retailer_name="Costco", retailer_resolved=False)
        message = _digest([_deal()], [{**LAPTOP, "closest": closest}, _category()])
        for part in (message.html, message.text):
            self.assertIn("Not yet", part)
            self.assertIn("Up to £400, 16GB RAM or more. 127 checked.", part)
            self.assertIn("£19.98 over budget", part)

    def test_earlier_match_that_is_still_live_is_not_called_not_yet(self):
        # Otherwise the digest after an alert would seem to deny the alert.
        earlier = _deal(5, title="ThinkPad L14 G3, 16GB RAM", price=339.99)
        message = _digest([_deal()], [{**LAPTOP, "still_live": earlier}, _category()])
        for part in (message.html, message.text):
            self.assertIn("Nothing new", part)
            self.assertIn("Still there:", part)
            self.assertNotIn("Not yet", part)
            self.assertNotIn("over budget", part)

    def test_pinned_match_is_the_star_however_hot_the_rest_are(self):
        match = _deal(1, category="Laptop for Dad", title="ThinkPad L14 G3, 16GB RAM", price=339.99)
        message = _digest([match, _deal(2, temperature=9000)], [LAPTOP, _category()], {"photo-1": PHOTO})
        self.assertEqual(message.subject, "Laptop for Dad: ThinkPad L14 G3 for £339.99, plus 1 more deal")
        self.assertIn("1 found", message.html)
        self.assertIn('alt="ThinkPad L14 G3, £339.99"', message.html)
        self.assertNotIn("Top deal", message.html)

    def test_star_is_the_hottest_deal_with_a_price(self):
        deals = [_deal(1), _deal(2, title="Air Fryer", price=40, temperature=900), _deal(3, price=None, temperature=5000)]
        message = _digest(deals, [_category()], {"photo-2": PHOTO})
        self.assertEqual(message.subject, "Air Fryer for £40, plus 2 more deals")
        self.assertIn('alt="Air Fryer, £40"', message.html)
        self.assertIn(">£40 at Argos</a>", message.html)

    def test_star_and_runners_up_are_never_a_sale(self):
        # Saturday 26 December's star was the first of these.
        sales = [_deal(90, title="Up To 50% Off 1,166 Lines + Extra 10% Off £25+ In App e.g. Otter Slippers £4", temperature=2504),
                 _deal(91, title="Next Winter Sale 2026 - Up to 50% off Clothing and Home", temperature=1898, category="Toys")]
        names = ["TVs", "Toys", "Gaming"]
        products = [_deal(n, category=names[n % 3]) for n in range(1, 10)]
        message = _digest(sales + products, [_category(n) for n in names])
        self.assertEqual(message.subject, "Telly 9 for £109, plus 10 more deals")
        top, below = message.html.split("Also hot")[0], message.html.split("Also hot")[1].split("<h2", 1)
        self.assertNotIn("Off", top.split("Top deal")[1])
        self.assertEqual(re.findall(r">Telly (\d+)<", below[0]), ["8", "7"])
        self.assertIn("Up To 50% Off", below[1])  # still there, in its category
        self.assertIn("Next Winter Sale", below[1])

    def test_only_sales_means_no_star(self):
        message = _digest([_deal(1, title="TV Clearance: up to 40% off")], [_category()])
        self.assertNotIn("Top deal", message.html)
        self.assertIn("TV Clearance", message.html)

    def test_star_button_says_where_it_really_goes(self):
        message = _digest([_deal(retailer_resolved=False, link_url="https://www.hotukdeals.com/deals/telly-1")], [_category()])
        self.assertIn(">£101 at Argos, see the post</a>", message.html)

    def test_runners_up_are_from_other_categories_and_not_repeated(self):
        names = ["TVs", "Toys", "Gaming"]
        deals = [_deal(n, category=names[n % 3]) for n in range(1, 13)]
        message = _digest(deals, [_category(n) for n in names])
        self.assertEqual(re.findall(r">Telly (\d+)<", message.html.split("Also hot")[1].split("<h2")[0]), ["11", "10"])
        for n in range(1, 13):
            self.assertEqual(message.html.count(f">Telly {n}<"), 1)

    def test_no_priced_deals_means_no_star(self):
        message = _digest([_deal(1, price=None), _deal(2, price=None)], [_category()])
        self.assertNotIn("Top deal", message.html)
        self.assertEqual(message.subject, "Telly 1, plus 1 more deal")

    def test_same_post_in_two_categories_is_shown_once(self):
        message = _digest([_deal(1), _deal(1, category="Toys")], [_category("TVs"), _category("Toys")])
        self.assertIn(">1</span> new deal</h1>", message.html)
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

    def test_says_how_often_it_comes(self):
        self.assertIn("every 2 days", _digest([_deal()], [_category()]).html)


class AlertTests(unittest.TestCase):
    def test_leads_with_the_match_and_leaves_out_everything_else(self):
        phone = _category("Small iPhone for Dad", pinned=True, max_price=300)
        match = _deal(1, category="Laptop for Dad", title="ThinkPad L14 G3, 16GB RAM", price=339.99)
        message = et.alert([match], [LAPTOP, phone], {"photo-1": PHOTO}, NOW)
        self.assertEqual(message.subject, "Laptop for Dad: ThinkPad L14 G3 for £339.99")
        self.assertIn("Found one</h1>", message.html)
        self.assertIn('alt="ThinkPad L14 G3, £339.99"', message.html)
        for part in (message.html, message.text):
            self.assertNotIn("Small iPhone for Dad", part)
            self.assertNotIn("Not yet", part)

    def test_matches_for_two_searches_go_in_one_email(self):
        phone = _category("Small iPhone for Dad", pinned=True, max_price=300)
        matches = [_deal(1, category="Laptop for Dad"), _deal(2, category="Small iPhone for Dad")]
        message = et.alert(matches, [LAPTOP, phone], {}, NOW)
        self.assertIn("Found 2</h1>", message.html)
        self.assertTrue(message.subject.endswith("plus 1 more deal"))
        self.assertIn("Small iPhone for Dad", message.html)

    def test_item_from_a_mixed_post_links_to_the_post_and_says_so(self):
        match = _deal(1, category="Laptop for Dad", one_of_several=True, retailer_resolved=False, photo=None)
        message = et.alert([match], [LAPTOP], {}, NOW)
        self.assertIn("One of several items in the post", message.html)
        self.assertIn(">£101 at Argos, see the post</a>", message.html)


class OtherEmailTests(unittest.TestCase):
    def test_nothing_new(self):
        message = et.nothing_new([LAPTOP, _category("TVs"), _category("Toys")], {}, NOW)
        self.assertIn("187 deals checked", message.html)
        self.assertIn("LAPTOP FOR DAD: Not yet", message.text)
        self.assertIn("Nothing new in TVs or Toys.", message.text)

    def test_problem_links_to_the_run_log(self):
        with mock.patch.dict(os.environ, {"GITHUB_REPOSITORY": "me/deals", "GITHUB_RUN_ID": "42"}):
            message = et.problem([("TVs", "the page didn't load."), ("Shop links", "none worked.")], NOW)
        self.assertEqual(message.subject, "Deal finder problem: TVs, Shop links")
        for part in (message.html, message.text):
            self.assertIn("https://github.com/me/deals/actions/runs/42", part)


class OneProductTests(unittest.TestCase):
    """Real hotukdeals titles, including the awkward ones."""

    def test_products(self):
        for title in (
            "Grand Theft Auto VI with A3 Poster - PS5 and Xbox Series X|S - Pre-Order",
            "The Spectrum - full-size retro computer with 48 games - free c+c - selected locations",
            "Next Men's Grey Loose Fit Textured Suit Trousers / Matching Jacket £13 (Full Suit £20) - Various Sizes",
            "MSI Katana 15 HX 15.6\" Gaming Laptop, RTX5060, 16GB, 1TB SSD - REFURB-A - With Code - sold by Currys Clearance",
            "Apple iPhone SE 2nd Gen 64GB Black - Refurb Excellent - w/code sold by teck.sale",
            "Baseus EP10 NC In-Ear Headphones Bluetooth Noise Cancelling 50% Off At Checkout",
            "XIAOMI Redmi Buds 6 Play, Wireless In-ear Earbuds, White / Blue / Pink (£9.99) / Black (£9.99 OOS)",
            "Hozelock - Select Hose 12.5mm x 50m Set, Up To 70% Recycled PVC",
        ):
            with self.subTest(title=title):
                self.assertTrue(et.is_one_product(title))

    def test_sales_lists_and_trips(self):
        for title in (
            "Up To 50% Off 1,166 Lines + Extra 10% Off £25+ In App e.g. Otter Slippers £4 - Free Click & Collect",
            "Clearance - Men's fashion and Further Reductions - Free Next Day C&C",
            "Half Price Patagonia & Smartwool - e.g Smartwool Merino Socks / Patagonia Better Sweater Jacket £65",
            "Sonos Black Friday - Sonos Ace Headphones / Arc Ultra £799 / 2X Era 100 SL Speakers £279 & More",
            "Black Friday - iPhone 13 £179 / iPhone 14 £199 / iPhone 15 £299 / iPhone 16 £429 / Samsung A23 £85",
            "Various Toys for £12 | E.g. Remote Control Toy Dump Truck / Manual Ride On Toy Excavator",
            "2 For £20 on Selected Toys (incl. LEGO, Hot Wheels & more) - Free C&C",
            "Cheap Cruise Megathread - P&O, MSC, Cunard, Costa & More",
            "2-Nt 2-Adults | Superior King Room | 4* DoubleTree Hilton Harrogate | Chateaubriand Steak Dinner",
            "Jan TWO nights stay Travelodge Bath City Centre (Bath Spa) - Sunday and Monday dates for 2 people",
        ):
            with self.subTest(title=title):
                self.assertFalse(et.is_one_product(title))


class WordingTests(unittest.TestCase):
    def test_money(self):
        self.assertEqual([et.money("£", v) for v in (40, 61.85, 1249.5, 2.0)], ["£40", "£61.85", "£1,249.50", "£2"])

    def test_age(self):
        hour = 3600
        for hours, expected in [(0.5, "just posted"), (1, "1 hour ago"), (30, "1 day ago"), (24 * 13, "13 days ago"),
                                (24 * 30, "4 weeks ago"), (24 * 90, "3 months ago")]:
            self.assertEqual(et.age(NOW.timestamp() - hours * hour, NOW), expected)

    def test_ends(self):
        for days, expected in [(0, ("Ends today", True)), (1, ("Ends tomorrow", True)), (2, ("Ends in 2 days", True)),
                               (5, ("Ends in 5 days", False)), (38, ("Ends 31 January", False)), (-1, ("", False))]:
            self.assertEqual(et.ends(_deal(ends_at=NOW.timestamp() + days * DAY), NOW), expected)
        self.assertEqual(et.ends(_deal(), NOW), ("", False))

    def test_sticker_note_is_the_most_pressing_fact(self):
        def note(search=None, **extra):
            return et._sticker_note(_deal(price=339.98, **extra), NOW, search)
        self.assertEqual(note(LAPTOP), "£60 under budget")
        self.assertEqual(note(LAPTOP, ends_at=NOW.timestamp() + DAY), "Ends tomorrow")
        self.assertEqual(note(needs_code=True, discount_pct=51), "With code")
        self.assertEqual(note(discount_pct=51), "51% off")
        self.assertEqual(note(shop_price=339.98), "Price checked")
        self.assertEqual(note(), "")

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
        built = _digest([_deal(title="Café kettle £5 off")], [_category()], {"photo-1": PHOTO})
        msg = self._sent(built)
        self.assertEqual(msg["From"], "Hidden Gem Deals <me@example.com>")
        self.assertTrue(msg["Date"] and msg["Message-ID"])
        self.assertEqual(msg.get_body(("plain",)).get_content().strip(), built.text.strip())
        self.assertEqual(msg.get_body(("html",)).get_content().strip(), built.html.strip())
        images = [p for p in msg.walk() if p.get_content_type() == "image/jpeg"]
        self.assertEqual([i.get_content() for i in images], list(built.images.values()))
        self.assertIn(f'src="cid:{images[0]["Content-ID"].strip("<>")}"', built.html)
        self.assertEqual(images[0].get_content_disposition(), "inline")

    def test_line_break_in_a_title_cannot_break_the_subject(self):
        msg = self._sent(et.Message("Deal\r\nBcc: someone@example.com", "text", "<p>hi</p>", {}))
        self.assertEqual(msg["Subject"], "Deal Bcc: someone@example.com")
        self.assertIsNone(msg["Bcc"])


if __name__ == "__main__":
    unittest.main()
