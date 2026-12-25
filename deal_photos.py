"""
Turns hotukdeals' photos into matching pictures for the emails.

They arrive in every shape: a tiny product in a sea of white, a wide banner, a
portrait box cover. Here they all become the same soft grey tile with the
product at a similar size. The star deal also gets its price stuck on as a
tilted yellow sticker. That's drawn into the picture because Gmail ignores the
CSS that would do it.

A photo that can't be read returns None. It should never stop an email.
"""

from io import BytesIO
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, ImageOps, ImageStat

FONT_FILE = Path(__file__).parent / "fonts" / "BarlowCondensed-ExtraBold.ttf"
TILE = (239, 241, 244)
YELLOW = (255, 225, 27)
INK = (20, 22, 26)

# Pictures are drawn at twice the size they're shown, for sharp phone screens.
STAR_SIZE = (1120, 640)


def _open(data):
    image = ImageOps.exif_transpose(Image.open(BytesIO(data))).convert("RGBA")
    white = Image.new("RGBA", image.size, "white")
    return Image.alpha_composite(white, image).convert("RGB")


def _jpeg(image, quality=82):
    out = BytesIO()
    image.save(out, "JPEG", quality=quality, optimize=True)
    return out.getvalue()


def _on_white(image):
    """Whether this is a product cut out on white. Judged by its edges, or by
    its corners when the product is cropped so tightly that it touches them."""
    small = image.resize((40, 40))
    white = lambda x, y: min(small.getpixel((x, y))) >= 238
    edge = [white(*spot) for i in range(40) for spot in ((i, 0), (i, 39), (0, i), (39, i))]
    corners = [white(x, y) for x in (0, 39) for y in (0, 39)]
    return sum(edge) >= len(edge) * 0.8 or (sum(corners) >= 3 and sum(edge) >= len(edge) * 0.25)


def _trim(image):
    """Cut away blank white margins, which vary wildly between shops."""
    difference = ImageChops.difference(image, Image.new("RGB", image.size, "white")).convert("L")
    box = difference.point(lambda value: 255 if value > 14 else 0).getbbox()
    return image.crop(box) if box else image


def _place(image, size, centre):
    """A product on a grey tile. `centre` is where it sits, left to right."""
    width, height = size
    scale = min(width * 0.84 / image.width, height * 0.84 / image.height, 2)
    image = image.resize((max(1, round(image.width * scale)), max(1, round(image.height * scale))), Image.LANCZOS)
    tile = Image.new("RGB", size, TILE)
    margin = round(width * 0.04)
    left = max(margin, min(round(width * centre - image.width / 2), width - image.width - margin))
    top = (height - image.height) // 2
    # Multiplying turns the photo's white into the tile's grey, with no seam.
    under = tile.crop((left, top, left + image.width, top + image.height))
    tile.paste(ImageChops.multiply(under, image), (left, top))
    return tile


def _extend(image, size):
    """The whole photo, with its own plain backdrop carried on to fill the
    tile. None if the sides that need extending aren't plain."""
    whole = ImageOps.contain(image, size, Image.LANCZOS)
    wide = whole.height < size[1]  # so it needs more backdrop above and below
    strip = 3
    if wide:
        ends = whole.crop((0, 0, whole.width, strip)), whole.crop((0, whole.height - strip, *whole.size))
    else:
        ends = whole.crop((0, 0, strip, whole.height)), whole.crop((whole.width - strip, 0, *whole.size))
    if any(max(ImageStat.Stat(end).stddev) > 12 for end in ends):
        return None
    first, last = (tuple(round(c) for c in ImageStat.Stat(end).mean) for end in ends)
    tile = Image.new("RGB", size, first)
    left, top = (size[0] - whole.width) // 2, (size[1] - whole.height) // 2
    tile.paste(last, (0, top, *size) if wide else (left, 0, *size))
    tile.paste(whole, (left, top))
    return tile


def _tile(image, size, centre=0.5):
    """The photo on a tile of exactly `size`, by whichever way suits its shape."""
    width, height = size
    if _on_white(image):
        return _place(_trim(image), size, centre)
    shape = (image.width / image.height) / (width / height)  # 1 is a perfect fit
    if not 0.9 <= shape <= 1.1:
        extended = _extend(image, size)
        if extended:
            return extended
    if 0.7 <= shape <= 1.9:
        return ImageOps.fit(image, size, Image.LANCZOS)
    if width < height * 1.3:
        return _place(image, size, centre)
    # A box cover on a wide tile: show all of it, over a blurred copy of itself.
    backdrop = ImageOps.fit(image, size, Image.LANCZOS).filter(ImageFilter.GaussianBlur(width / 28))
    backdrop = Image.blend(backdrop, Image.new("RGB", size, TILE), 0.35)
    whole = ImageOps.contain(image, size, Image.LANCZOS)
    backdrop.paste(whole, ((width - whole.width) // 2, (height - whole.height) // 2))
    return backdrop


def _sticker(price, note):
    """A reduced sticker: small £ and pence, big pounds, as on a shelf label.
    `note` goes in a black strip along the top."""
    pounds, _, pence = price.lstrip("£").partition(".")
    big = ImageFont.truetype(FONT_FILE, 190 if len(pounds) < 4 else 150)
    small = ImageFont.truetype(FONT_FILE, 92 if len(pounds) < 4 else 74)
    strip = ImageFont.truetype(FONT_FILE, 50)
    parts = [("£", small), (pounds, big)] + ([(pence, small)] if pence else [])
    widths = [font.getlength(text) for text, font in parts]
    gap, pad = 8, 34
    price_width = sum(widths) + gap * (len(parts) - 1)
    width = round(max(price_width, strip.getlength(note) if note else 0) + pad * 2)
    # Capital height, so digits can be centred by eye rather than by line box.
    top_of = {id(font): font.getbbox("0")[1] for font in (big, small)}
    digits = big.getbbox("0")[3] - top_of[id(big)]
    strip_height = 72 if note else 0
    height = strip_height + digits + 60

    label = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(label)
    draw.rounded_rectangle((0, 0, width - 1, height - 1), 16, fill=YELLOW)
    if note:
        draw.rounded_rectangle((0, 0, width - 1, strip_height + 16), 16, fill=INK)
        draw.rectangle((0, strip_height, width, strip_height + 17), fill=YELLOW)
        draw.text((width / 2, strip_height / 2), note, font=strip, fill=YELLOW, anchor="mm")
    x, y = (width - price_width) / 2, strip_height + 30
    for (text, font), text_width in zip(parts, widths):
        draw.text((x, y - top_of[id(font)]), text, font=font, fill=INK)
        x += text_width + gap

    label = label.rotate(5, Image.BICUBIC, expand=True)
    margin = 40
    canvas = Image.new("RGBA", (label.width + margin * 2, label.height + margin * 2), (0, 0, 0, 0))
    shadow = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    shadow.paste((20, 22, 26, 105), (margin, margin + 10), label.getchannel("A"))
    canvas = Image.alpha_composite(canvas, shadow.filter(ImageFilter.GaussianBlur(14)))
    canvas.alpha_composite(label, (margin, margin))
    return canvas


def tile(data, width, height):
    """A photo as a JPEG tile, or None if it can't be read."""
    try:
        return _jpeg(_tile(_open(data), (width, height)))
    except Exception as e:
        print(f"  [!] Couldn't prepare a photo ({type(e).__name__}: {e})")
        return None


def star(data, price, note=""):
    """The star deal's wide photo with its price stuck on, or None."""
    try:
        picture = _tile(_open(data), STAR_SIZE, centre=0.4)
        sticker = _sticker(price, note)
        edge = -10  # the shadow's margin may run off the picture, the label won't
        right, bottom = picture.width - sticker.width - edge, picture.height - sticker.height - edge
        picture.paste(sticker, (right, bottom), sticker)
        return _jpeg(picture)
    except Exception as e:
        print(f"  [!] Couldn't prepare the star photo ({type(e).__name__}: {e})")
        return None
