#!/usr/bin/env python3
"""
Tests for deal_photos.py, using drawn stand-ins for the kinds of photo
hotukdeals has. Run with:  python -m unittest test_deal_photos -v
"""

import io
import unittest
from contextlib import redirect_stdout

from PIL import Image, ImageDraw

import deal_photos as dp

RED = (200, 30, 30)


def _photo(size, background, product=None):
    image = Image.new("RGB", size, background)
    if product:
        ImageDraw.Draw(image).rectangle(product, fill=RED)
    out = io.BytesIO()
    image.save(out, "JPEG", quality=95)
    return out.getvalue()


def _read(data):
    return Image.open(io.BytesIO(data)).convert("RGB")


def _near(pixel, colour, slack=14):
    return all(abs(a - b) <= slack for a, b in zip(pixel, colour))


def _width_of_red(image, y):
    return sum(_near(image.getpixel((x, y)), RED, 40) for x in range(image.width))


class TileTests(unittest.TestCase):
    def test_small_product_in_a_sea_of_white_is_enlarged_on_a_grey_tile(self):
        tile = _read(dp.tile(_photo((400, 400), "white", (170, 170, 230, 230)), 150, 150))
        self.assertEqual(tile.size, (150, 150))
        self.assertTrue(_near(tile.getpixel((3, 3)), dp.TILE))
        self.assertGreater(_width_of_red(tile, 75), 100)  # it was 15% of the photo's width

    def test_product_cropped_tight_to_its_edges_still_counts_as_on_white(self):
        photo = Image.new("RGB", (200, 400), "white")
        ImageDraw.Draw(photo).rounded_rectangle((0, 0, 199, 399), 60, fill=RED)
        out = io.BytesIO()
        photo.save(out, "JPEG", quality=95)
        tile = _read(dp.tile(out.getvalue(), 150, 150))
        self.assertTrue(_near(tile.getpixel((5, 75)), dp.TILE))

    def test_plain_backdrop_is_extended_not_cropped(self):
        beige = (214, 200, 186)
        tile = _read(dp.tile(_photo((600, 300), beige, (100, 80, 500, 220)), 150, 150))
        self.assertTrue(_near(tile.getpixel((75, 4)), beige))
        self.assertGreater(_width_of_red(tile, 75), 90)  # all 400 of its 600 pixels

    def test_scene_fills_the_tile(self):
        scene = Image.effect_noise((600, 400), 90).convert("RGB")
        out = io.BytesIO()
        scene.save(out, "JPEG")
        tile = _read(dp.tile(out.getvalue(), 150, 150))
        self.assertFalse(all(_near(tile.getpixel((x, 2)), dp.TILE) for x in range(0, 150, 10)))

    def test_transparent_photo_goes_on_the_tile_not_on_black(self):
        image = Image.new("RGBA", (200, 200), (0, 0, 0, 0))
        ImageDraw.Draw(image).rectangle((60, 60, 140, 140), fill=(*RED, 255))
        out = io.BytesIO()
        image.save(out, "PNG")
        self.assertTrue(_near(_read(dp.tile(out.getvalue(), 150, 150)).getpixel((3, 3)), dp.TILE))

    def test_unreadable_photo_is_none(self):
        with redirect_stdout(io.StringIO()):
            self.assertIsNone(dp.tile(b"not a photo", 150, 150))
            self.assertIsNone(dp.star(b"not a photo", "£10"))


class StarTests(unittest.TestCase):
    def test_sticker_is_on_the_right_and_never_runs_off_the_picture(self):
        photo = _photo((400, 400), "white", (100, 100, 300, 300))
        for price, note in [("£4", ""), ("£61.85", "Price checked"), ("£1,249.96", "£250 under budget")]:
            with self.subTest(price=price):
                star = _read(dp.star(photo, price, note))
                self.assertEqual(star.size, dp.STAR_SIZE)
                yellow = [(x, y) for x in range(0, star.width, 4) for y in range(0, star.height, 4)
                          if _near(star.getpixel((x, y)), dp.YELLOW, 30)]
                self.assertGreater(len(yellow), 400)
                self.assertGreater(min(x for x, _ in yellow), star.width * 0.4)
                self.assertLess(max(x for x, _ in yellow), star.width - 8)
                self.assertLess(max(y for _, y in yellow), star.height - 8)


if __name__ == "__main__":
    unittest.main()
