"""
The emails deal_finder.py sends: the deals digest, the alert for a pinned
search, the "nothing new" note and the problem report. Each function returns a
Message. Nothing here touches the network or SMTP, so every email can be tested
and previewed offline.

The look is a UK supermarket reduced sticker: black on yellow, used only for
the header and for prices that meet the search. A price that doesn't (the
"closest" deal in a pinned search) gets a grey label instead.

Each digest has one star: the best match for a pinned search, or else the
hottest single product. It gets a big photo with its price stuck on. Everything after it
gets smaller, so the eye always has somewhere to start.

Mail apps aren't browsers, so this file sticks to a few rules:
- Tables and inline styles only. The <style> block adds dark mode and stops
  iOS turning dates into blue links; the email still works where it's stripped.
- Nothing loads from the internet. Photos travel inside the message as cid:
  images. An earlier design loaded a web font and was marked as spam.
- Gmail hides everything past about 102KB of HTML. An earlier design reached
  133KB, so its last categories were never seen. _fit() keeps this one under.
"""

import html
import os
import re
from datetime import datetime, timezone
from typing import NamedTuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import deal_photos

# How often to send the digest, in whole days. deal_finder.digest_due() uses it
# too, so changing it here is all it takes. Alerts don't wait for it.
EMAIL_EVERY_DAYS = 2

# Leaves room for the few percent that encoding the message adds.
MAX_HTML_BYTES = 92_000

# How many other deals there must be before two runners-up are picked out.
MIN_DEALS_FOR_RUNNERS_UP = 6

FONT = "-apple-system,'Segoe UI',Roboto,Arial,sans-serif"
# Heavy condensed type, as on a shelf label: built into iPhones and Macs, then
# Android, then Windows with Office. Set by the "label" class to keep rows
# short, with Arial inline for apps that drop <style>.
LABEL_FONT = "'Avenir Next Condensed',sans-serif-condensed,'Arial Narrow',Arial,sans-serif"
CODE_FONT = "ui-monospace,Menlo,Consolas,monospace"

YELLOW = "#FFE11B"
INK = "#14161A"
SOFT = "#565C66"
LINE = "#E1E4E8"
CARD = "#FFFFFF"
PANEL = "#F2F3F5"
PAGE = "#E6E8EB"
GREY_LABEL = "#D9DCE1"
WARN = "#B3261E"

# Separate blocks, because Gmail drops a whole one if it dislikes any of it.
# The first stops Outlook on Windows swapping unknown fonts for Times.
HEAD_CSS = """<!--[if mso]><style>*{font-family:Arial,sans-serif!important}</style><![endif]-->
<style>
:root{color-scheme:light dark;supported-color-schemes:light dark}
.label{font-family:LABEL_FONT!important}
a[x-apple-data-detectors]{color:inherit!important;text-decoration:none!important;font:inherit!important}
@media (min-width:640px){.outer{padding:24px 0!important}}
@media (max-width:350px){h1{font-size:30px!important}}
</style>
<style>
@media (prefers-color-scheme:dark){
.page{background:#0C0D10!important}
.card,.head{background:#17191D!important}
.headink{color:#FFE11B!important}
.button{background:#FFE11B!important;color:#14161A!important}
.panel{background:#22252B!important}
.ink{color:#F2F3F5!important}
.soft{color:#A9B0BB!important}
.line{border-color:#31353D!important}
.rule{border-color:#6B7280!important}
.warn{color:#FF9C8F!important}
.grey{background:#454B56!important;color:#F2F3F5!important}
.blank{background:#343942!important;color:#7C8491!important}
}
</style>""".replace("LABEL_FONT", LABEL_FONT)


EVERY = "day" if EMAIL_EVERY_DAYS == 1 else f"{EMAIL_EVERY_DAYS} days"


class Message(NamedTuple):
    subject: str
    text: str
    html: str
    images: dict  # {content id: jpeg bytes}


# --- Wording ----------------------------------------------------------------

def uk_now():
    try:
        return datetime.now(ZoneInfo("Europe/London"))
    except ZoneInfoNotFoundError:  # Windows without the tzdata package
        return datetime.now(timezone.utc)


def _when(now):
    return f"{now:%A} {now.day} {now:%B}, {now.hour % 12 or 12}:{now:%M}{'am' if now.hour < 12 else 'pm'}"


def _plural(count, word):
    return f"{count:,} {word}{'' if count == 1 else 's'}"


def money(currency, amount):
    """£40, £61.85, £1,249.96: pence only when there are some."""
    return f"{currency}{amount:,.2f}".removesuffix(".00")


def age(posted_at, now):
    """How old a post is, or "" if unknown. Old posts have often ended."""
    if not posted_at:
        return ""
    hours = (now.timestamp() - posted_at) / 3600
    if hours < 1:
        return "just posted"
    if hours < 24:
        return f"{_plural(int(hours), 'hour')} ago"
    days = int(hours / 24)
    if days < 14:
        return f"{_plural(days, 'day')} ago"
    if days < 60:
        return f"{_plural(days // 7, 'week')} ago"
    return f"{_plural(days // 30, 'month')} ago"


def shorten(text, limit):
    if len(text) <= limit:
        return text
    text = text[:limit].rsplit(" ", 1)[0]
    # Don't stop on a loose end: "Kettle with…"
    return re.sub(r"(?:[\s,.:|/(&+–-]|\s(?:with|and|for|the|of|in|to|or|a))+$", "", text) + "…"


_TITLE_BREAK = re.compile(r"\s+[-–—]\s+|\s*\|+\s*|,\s+|:\s+|\s+(?=\()")


def split_title(title, limit=105):
    """hotukdeals titles cram everything into one line. Split off the product's
    name, which is shown in bold, from the details after it."""
    title = " ".join(title.split())
    name, details = title, ""
    for match in _TITLE_BREAK.finditer(title):
        if match.start() >= 10:
            name, details = title[:match.start()], title[match.end():]
            break
    name = shorten(name, limit)
    room = limit - len(name)
    return name, shorten(details, room) if room >= 15 else ""


def _subject_line(deal, others):
    name = shorten(split_title(deal["title"])[0], 45)
    price = f" for {money(deal['currency'], deal['price'])}" if deal["price"] else ""
    return f"{name}{price}" + (f", plus {_plural(others, 'more deal')}" if others else "")


def _search_rule(search):
    rule = f"Up to {money(search['currency'], search['max_price'])}"
    if search["min_ram_gb"]:
        rule += f", {search['min_ram_gb']}GB RAM or more"
    return rule


def _search_result(search, found):
    if not search["fetch_ok"]:
        return "Not checked"
    if found:
        return f"{found} found"
    return "Nothing new" if search["still_live"] else "Not yet"


def _search_details(search):
    if not search["fetch_ok"]:
        return "The page didn't load this time."
    return f"{_search_rule(search)}. {search['listings_found']:,} checked."


def ends(deal, now):
    """When a deal finishes, and whether that's before the next email is due:
    (text, bool). ("", False) if there's no end date."""
    if not deal["ends_at"]:
        return "", False
    last_day = datetime.fromtimestamp(deal["ends_at"], now.tzinfo).date()
    days = (last_day - now.date()).days
    if days < 0:
        return "", False
    if days < 2:
        return ("Ends today", "Ends tomorrow")[days], True
    if days < 14:
        return f"Ends in {days} days", days <= EMAIL_EVERY_DAYS
    return f"Ends {last_day.day} {last_day:%B}", False


def shop_price_note(deal):
    """How the shop's own live price compares with the posted one, and whether
    it's worth a warning: (text, bool). ("", False) if it couldn't be read.
    Within 3% counts as the same, to allow for rounding."""
    posted, shop = deal["price"], deal["shop_price"]
    if not posted or not shop:
        return "", False
    if abs(shop - posted) / posted <= 0.03:
        return "Price confirmed on the shop's page", False
    shown = money(deal["currency"], shop)
    if shop > posted and deal["needs_code"]:  # expected: the code brings it down
        return f"{shown} before the code", False
    return f"Now {shown} on the shop's page", shop > posted


def _saving(deal):
    if not deal["discount_pct"]:
        return ""
    return f"Was {money(deal['currency'], deal['original_price'])}, {deal['discount_pct']}% off"


def _delivery(deal):
    return f"Plus {money(deal['currency'], deal['delivery'])} delivery" if deal["delivery"] else ""


def _sticker_note(deal, now, search=None):
    """The one thing most worth knowing about the star's price, in a word or
    two for its sticker."""
    ending, soon = ends(deal, now)
    if soon:
        return ending
    if search:
        spare = int(search["max_price"] - deal["price"])
        return f"{money(deal['currency'], spare)} under budget" if spare else "On budget"
    if deal["needs_code"]:
        return "With code"
    if deal["discount_pct"]:
        return f"{deal['discount_pct']}% off"
    return "Price checked" if shop_price_note(deal)[0].startswith("Price confirmed") else ""


def _over_budget(deal, search):
    return f"{money(deal['currency'], deal['price'] - search['max_price'])} over budget"


def _listed(names):
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} or {names[-1]}"


def _quiet_line(categories):
    """Accounts for the categories that have no deals to show."""
    quiet = [c["name"] for c in categories if c["fetch_ok"]]
    failed = [c["name"] for c in categories if not c["fetch_ok"]]
    sentences = []
    if quiet:
        sentences.append(f"Nothing new in {_listed(quiet)}.")
    if failed:
        sentences.append(f"Couldn't check {_listed(failed)} this time.")
    return " ".join(sentences)


# --- HTML pieces ------------------------------------------------------------

def _esc(text):
    return html.escape(str(text), quote=True)


def _label(text, size=19, grey=False):
    background, css = (GREY_LABEL, "label grey") if grey else (YELLOW, "label")
    return (f'<span class="{css}" style="display:inline-block;background:{background};color:{INK};border-radius:3px;'
            f'padding:1px 7px;font:800 {size}px/{size + 6}px Arial,sans-serif">{_esc(text)}</span>')


def _short_post_url(url):
    """hotukdeals' own share link, a third the length of the full address.
    With 50 deals that decides whether the email fits (see _fit)."""
    return re.sub(r"/deals/.*-(\d+)$", r"/share-deal/\1", url)


class _Pictures:
    """Prepares photos as an email needs them, each one once."""

    def __init__(self, originals):
        self._originals = originals  # {url: jpeg bytes}
        self._made = {}  # {(url, how): (content id, jpeg bytes or None)}

    def _content_id(self, deal, how, make):
        photo = self._originals.get(deal["photo"]["url"]) if deal["photo"] else None
        if not photo:
            return None
        key = (deal["photo"]["url"], how)
        if key not in self._made:
            self._made[key] = (f"p{len(self._made)}@deals", make(photo))
        cid, picture = self._made[key]
        return cid if picture else None

    def tile(self, deal, width, height):
        return self._content_id(deal, (width, height), lambda photo: deal_photos.tile(photo, width, height))

    def star(self, deal, price, note):
        return self._content_id(deal, (price, note), lambda photo: deal_photos.star(photo, price, note))

    def used_in(self, page):
        """{content id: jpeg bytes} for the finished page only. Mail apps list
        pictures that aren't used as attachments."""
        return {cid: picture for cid, picture in self._made.values() if picture and f'"cid:{cid}"' in page}


def _tile_html(deal, pictures, box):
    cid = pictures.tile(deal, 152, 152)
    if cid:
        return (f'<img src="cid:{cid}" width="{box}" height="{box}" alt="" '
                f'style="display:block;border:0;border-radius:6px">')
    return (f'<table role="presentation" cellpadding="0" cellspacing="0"><tr><td class="label blank" width="{box}" '
            f'height="{box}" align="center" style="background:{LINE};border-radius:6px;color:#8A919C;'
            f'font:800 {box // 3}px/1 Arial,sans-serif">{_esc(deal["currency"])}</td></tr></table>')


def _price_html(deal, size=19, grey=False):
    """The price label and shop. The shop is only underlined if that's really
    where the link goes, rather than to the hotukdeals post."""
    shop = _esc(deal["retailer_name"] or "hotukdeals")
    if deal["retailer_resolved"]:
        shop = f"<u>{shop}</u>"
    if not deal["price"]:
        return f"No price given, see {shop}" if deal["retailer_resolved"] else "No price given, see <u>the post</u>"
    return f'{_label(money(deal["currency"], deal["price"]), size, grey)}&nbsp; at {shop}'


def _facts_html(deal, now):
    """The small print under a deal, one fact per line, most pressing first."""
    warning = f'<span class="warn" style="color:{WARN}">%s</span>'
    ending, soon = ends(deal, now)
    note, higher = shop_price_note(deal)
    lines = [warning % ending if soon else ending] if ending else []
    if deal["one_of_several"]:
        lines.append("One of several items in the post")
    if deal["voucher_code"]:
        lines.append(f'Use code <span class="ink" style="border:1px dashed #9AA1AC;border-radius:3px;padding:0 5px;'
                     f'color:{INK};font:600 13px/18px {CODE_FONT}">{_esc(deal["voucher_code"])}</span>')
    elif deal["needs_code"]:
        lines.append("Needs a code, shown on the hotukdeals post")
    lines += [_esc(line) for line in (_saving(deal), _delivery(deal)) if line]
    if note:
        lines.append(warning % _esc(note) if higher else _esc(note))
    heat = f'{deal["temperature"]:,.0f}° on hotukdeals' if deal["temperature"] is not None else "hotukdeals post"
    posted = age(deal["posted_at"], now)
    lines.append(f'<a href="{_esc(_short_post_url(deal["url"]))}" class="soft" style="color:{SOFT}">{heat}</a>'
                 + (f", {posted}" if posted else ""))
    return (f'<div class="soft" style="color:{SOFT};font-size:13px;line-height:19px;padding-top:5px">'
            f'{"<br>".join(lines)}</div>')


def _title_html(deal, limit, size):
    name, details = split_title(deal["title"], limit)
    if details:
        details = f' <span class="soft" style="color:{SOFT};font-weight:400">{_esc(details)}</span>'
    return f'<span style="font-weight:600;font-size:{size}px;line-height:{size + 5}px">{_esc(name)}{details}</span>'


def _shop_link(deal, inner):
    return f'<a href="{_esc(deal["link_url"])}" class="ink" style="color:{INK};text-decoration:none">{inner}</a>'


def _deal_row(deal, pictures, now, first=False):
    """One deal as a table row: photo, then title, price and small print."""
    border = "" if first else f"border-top:1px solid {LINE};"
    return (
        f'<tr valign="top"><td width="90" style="padding:14px 0">{_shop_link(deal, _tile_html(deal, pictures, 76))}</td>'
        f'<td class="line" style="{border}padding:13px 0 14px;font:400 14px/20px {FONT}">'
        + _shop_link(deal, f'{_title_html(deal, 105, 15)}<br>'
                           f'<span style="display:inline-block;padding-top:7px">{_price_html(deal)}</span>')
        + f"{_facts_html(deal, now)}</td></tr>"
    )


def _star_html(deal, pictures, now, search=None):
    """The one deal worth stopping for: a wide photo with its price stuck on."""
    price = money(deal["currency"], deal["price"])
    name, details = split_title(deal["title"], 130)
    cid = pictures.star(deal, price, _sticker_note(deal, now, search))
    if cid:
        photo = (f'<img src="cid:{cid}" width="560" alt="{_esc(name)}, {_esc(price)}" '
                 f'style="display:block;border:0;width:100%;height:auto;border-radius:8px">')
    else:
        photo = _label(price, 44)
    button = f"{price} at {deal['retailer_name']}" if deal["retailer_name"] else price
    if not deal["retailer_resolved"]:
        button += ", see the post"
    details = (f'<div class="soft" style="color:{SOFT};font-size:15px;line-height:21px;padding-top:3px">'
               f'{_esc(details)}</div>') if details else ""
    return (
        f'<div style="font:400 15px/21px {FONT}">{_shop_link(deal, photo)}'
        f'<div class="label ink" style="color:{INK};font:800 27px/30px Arial,sans-serif;padding-top:14px">{_esc(name)}</div>'
        f'{details}<div style="padding:14px 0 5px"><a href="{_esc(deal["link_url"])}" class="button" '
        f'style="display:inline-block;background:{INK};color:{YELLOW};border-radius:5px;padding:12px 20px;'
        f'font-weight:600;font-size:16px;line-height:22px;text-decoration:none">{_esc(button)}</a></div>'
        f"{_facts_html(deal, now)}</div>"
    )


def _pair_html(deals, pictures, now):
    """Two runners-up side by side, at any screen width."""
    cells = []
    for deal, padding in zip(deals, ("0 8px 0 0", "0 0 0 8px")):
        cid = pictures.tile(deal, 480, 400)
        photo = (f'<img src="cid:{cid}" width="272" alt="" style="display:block;border:0;width:100%;height:auto;'
                 f'border-radius:6px">') if cid else _tile_html(deal, pictures, 76)
        cells.append(f'<td width="50%" style="padding:{padding};font:400 14px/20px {FONT}">'
                     + _shop_link(deal, f'{photo}<span style="display:inline-block;padding:10px 0 5px">'
                                        f'{_price_html(deal)}</span><br>{_title_html(deal, 70, 15)}')
                     + f"{_facts_html(deal, now)}</td>")
    return f'<div style="padding-top:12px">{_table([f"""<tr valign="top">{"".join(cells)}</tr>"""])}</div>'


def _table(rows):
    return f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0">{"".join(rows)}</table>'


def _heading(text, size=22):
    return (f'<h2 class="label ink" style="margin:0;color:{INK};font:800 {size}px/{size + 4}px Arial,sans-serif">'
            f"{_esc(text)}</h2>")


def _paragraph(text, style=""):
    return f'<p class="soft" style="margin:0;color:{SOFT};font:400 14px/20px {FONT};{style}">{text}</p>'


def _search_html(search, deals, pictures, now, first, star=None):
    """A pinned search. Always shown, so no match is an answer, not a silence:
    a line or two when there's nothing, and the star treatment when there is."""
    result = _label(_search_result(search, len(deals)), 15, grey=not deals)
    parts = [_table([f'<tr valign="top"><td>{_heading(search["name"])}</td><td align="right" '
                     f'style="white-space:nowrap;padding-left:12px">{result}</td></tr>']),
             _paragraph(_esc(_search_details(search)), "padding-top:2px")]
    if star:
        parts.append(f'<div style="padding-top:14px">{_star_html(star, pictures, now, search)}</div>')
    others = [d for d in deals if d is not star]
    if others:
        parts.append(_table(_deal_row(d, pictures, now, first=i == 0) for i, d in enumerate(others)))
    if not deals and (search["still_live"] or search["closest"]):
        parts.append(_nothing_new_html(search, pictures, now))
    border = "" if first else f"border-top:1px solid {LINE};"
    return (f'<tr><td class="panel" style="background:{PANEL};padding:0 20px"><div class="line" '
            f'style="{border}padding:16px 0 18px">{"".join(parts)}</div></td></tr>')


def _nothing_new_html(search, pictures, now):
    """An earlier match that's still live, or the nearest miss. Kept small:
    it's context, not news."""
    deal = search["still_live"] or search["closest"]
    lead, why = ("Still there:", "already sent") if search["still_live"] else ("Closest:", _over_budget(deal, search))
    posted = age(deal["posted_at"], now)
    text = (f'<span class="soft" style="color:{SOFT}">{lead}</span> '
            f'<b style="font-weight:600">{_esc(split_title(deal["title"], 60)[0])}</b><br>'
            f'<span style="display:inline-block;padding:3px 0 2px">{_price_html(deal, 15, not search["still_live"])}</span><br>'
            f'<span class="soft" style="color:{SOFT};font-size:13px">{_esc(why[0].upper() + why[1:])}'
            f'{f", posted {posted}" if posted else ""}</span>')
    row = (f'<tr><td width="82">{_shop_link(deal, _tile_html(deal, pictures, 68))}</td>'
           f'<td style="font:400 14px/20px {FONT}">{_shop_link(deal, text)}</td></tr>')
    return f'<div style="padding-top:12px">{_table([row])}</div>'


def _section_html(title, rows, more_url=None):
    """A headed section. `rows` is a list of table rows, or any other HTML."""
    more = ""
    if more_url:
        more = (f'<td align="right" valign="bottom" style="font:400 13px/20px {FONT}">'
                f'<a href="{_esc(more_url)}" class="soft" style="color:{SOFT}">See more</a></td>')
    return (f'<tr><td style="padding:26px 20px 0"><div class="rule" style="border-top:3px solid {INK};padding-top:10px">'
            f'{_table([f"<tr><td>{_heading(title)}</td>{more}</tr>"])}'
            f'{rows if isinstance(rows, str) else _table(rows)}</div></td></tr>')


def _page(headline, subline, now, preview, rows, count=None, prices=True, when=None):
    """The frame all three emails share. `count` is set huge before the
    headline. `preview` is the grey text an inbox shows after the subject; the
    invisible padding stops body text joining it."""
    number = f'<span style="font-size:96px">{count:,}</span> ' if count else ""
    subline = f'<div style="padding-top:{0 if count else 8}px">{_esc(subline)}</div>' if subline else ""
    repo = os.environ.get("GITHUB_REPOSITORY")
    settings = ""
    if repo:
        settings = (f' <a href="https://github.com/{_esc(repo)}/blob/main/watch_categories.json" class="soft" '
                    f'style="color:{SOFT}">Change what it looks for</a>.')
    return (
        '<!doctype html><html lang="en-GB"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<meta name="color-scheme" content="light dark"><meta name="supported-color-schemes" content="light dark">'
        '<meta name="format-detection" content="telephone=no,date=no,address=no,email=no,url=no">'
        f"<title>Hidden Gem Deals</title>{HEAD_CSS}</head>"
        f'<body class="page" style="margin:0;padding:0;background:{PAGE};-webkit-text-size-adjust:100%">'
        f'<div style="display:none;max-height:0;overflow:hidden">{_esc(preview)}{"&#847;&zwnj;&nbsp;" * 60}</div>'
        f'<table role="presentation" class="page" width="100%" cellpadding="0" cellspacing="0" style="background:{PAGE}">'
        '<tr><td class="outer" align="center">'
        '<table role="presentation" class="card" width="600" cellpadding="0" cellspacing="0" '
        f'style="width:100%;max-width:600px;background:{CARD};text-align:left">'
        f'<tr><td class="head headink" style="background:{YELLOW};color:{INK};padding:14px 20px 16px;'
        f'font:400 15px/21px {FONT}">'
        + _table([f'<tr class="headink" style="color:{INK};font:400 14px/20px {FONT}"><td><b style="font-weight:600">'
                  f'Hidden Gem Deals</b></td><td align="right">{now:%a} {now.day} {now:%B}</td></tr>'])
        + f'<h1 class="label" style="margin:0;padding-top:{8 if count else 10}px;'
        f'font:800 {38 if count else 46}px/{78 if count else 48}px Arial,sans-serif">{number}{_esc(headline)}</h1>'
        f"{subline}</td></tr>"
        f'{"".join(rows)}'
        f'<tr><td style="padding:26px 20px 30px"><div class="line" style="border-top:1px solid {LINE};padding-top:16px">'
        + (_paragraph("Prices come from hotukdeals posts and can change or run out, so check the shop's page before "
                      "you pay. Degrees are hotukdeals votes: the higher, the more people rate the deal.",
                      "font-size:13px;padding-bottom:8px") if prices else "")
        + _paragraph(f"{when or f'You get this every {EVERY}, and an alert in between if a search at the top finds something.'}"
                     f"{settings}", "font-size:13px")
        + "</div></td></tr></table></td></tr></table></body></html>"
    )


# --- Plain text, for anything that can't show HTML --------------------------

def _deal_text(deal, now, over=None):
    price = money(deal["currency"], deal["price"]) if deal["price"] else "No price given"
    where = f" at {deal['retailer_name']}" if deal["retailer_name"] else ""
    code = "Needs a code, shown on the hotukdeals post" if deal["needs_code"] else ""
    if deal["voucher_code"]:
        code = f"Use code {deal['voucher_code']}"
    heat = f"{deal['temperature']:,.0f}° on hotukdeals" if deal["temperature"] is not None else ""
    facts = [ends(deal, now)[0], "One of several items in the post" if deal["one_of_several"] else "", over, _saving(deal), code, _delivery(deal), shop_price_note(deal)[0], heat,
             age(deal["posted_at"], now).capitalize()]
    return (f"* {' '.join(deal['title'].split())}\n"
            f"  {'. '.join([price + where, *(f for f in facts if f)])}.\n"
            f"  {deal['link_url']}\n")


def _search_text(search, deals, now):
    lines = [f"{search['name'].upper()}: {_search_result(search, len(deals))}", _search_details(search), ""]
    lines += [_deal_text(d, now) for d in deals]
    if not deals and search["still_live"]:
        lines += ["Still there:", _deal_text(search["still_live"], now, "Already sent")]
    elif not deals and search["closest"]:
        lines += ["Closest:", _deal_text(search["closest"], now, _over_budget(search["closest"], search))]
    return "\n".join(lines)


# --- The emails -------------------------------------------------------------

def _fit(build):
    """The fullest version of an email that Gmail will show without cutting off.
    build(n) renders it with at most n deals per category, or all if None."""
    page = build(None)
    for per_category in (5, 4, 3, 2, 1):
        if len(page.encode()) <= MAX_HTML_BYTES:
            break
        page = build(per_category)
        print(f"  Trimmed to {per_category} deals per category so Gmail shows the whole email.")
    return page


# Written against 650 real titles. Loose on purpose: wrongly passing over a
# product costs nothing, because the next one gets the spot.
_SALE = re.compile(
    r"\b(?:sale|clearance|reductions|megathread|site-?wide)\b"
    r"|\bup ?to \d+% ?off|\bfrom (?:only )?£|\be\.?g\b"  # "e.g." means there are others
    r"|[&+]\s*(?:lots |much )?more\b|\band more\b"
    r"|\bselected (?:items|lines|styles|products|ranges?|toys|games)\b|\bon selected\b"
    r"|\d\+? (?:items|lines|styles|choices|products)\b|^various\b|\b\d for \d\b", re.IGNORECASE)
_TRIP = re.compile(
    r"\b\d+[ -]?(?:nights?|nts?)\b|\bnights? stay\b"
    r"|\b(?:hotel|cruises?|flights?|all[ -]inc(?:lusive)?|spa (?:break|day|escape))\b", re.IGNORECASE)
_SELLER = re.compile(r"\bsold\b.{0,20}?\bby\b.*", re.IGNORECASE)


def is_one_product(title):
    """Whether a post is about one product, rather than a whole sale, a list of
    different products or a trip."""
    title = _SELLER.sub("", title)  # or "sold by Currys Clearance" looks like a sale
    return not (_SALE.search(title) or _TRIP.search(title) or title.count("£") >= 3)


def _choose(matches, others):
    """The star of the email and the two runners-up: (deal or None, [deals]).
    A match for a pinned search beats any other deal, however hot. The rest are
    always one product each, never a sale, which has no one price or photo worth
    showing big. Sales still appear in their category's list."""
    star = next((d for d in matches if d["price"]), None)
    hottest = sorted((d for d in others if d["price"] and is_one_product(d["title"])),
                     key=lambda d: -(d["temperature"] or 0))
    if not star and hottest:
        star = hottest[0]
    left = [d for d in others if d is not star]
    runners_up = []
    for deal in hottest:  # each from a different category, for variety
        if deal is not star and deal["category"] not in {d["category"] for d in [star, *runners_up]}:
            runners_up.append(deal)
    return star, runners_up[:2] if len(left) >= MIN_DEALS_FOR_RUNNERS_UP and len(runners_up) >= 2 else []


def digest(deals, categories, photos, now=None):
    """`deals` in the order to show them; `categories` is one health entry per
    category, as returned by process_category; `photos` is {url: jpeg_bytes}."""
    now = now or uk_now()
    pictures = _Pictures(photos)
    unique = {}
    for deal in deals:  # the same post can turn up in two categories
        unique.setdefault(deal["url"], deal)
    deals = list(unique.values())
    by_category = {c["name"]: [d for d in deals if d["category"] == c["name"]] for c in categories}
    pinned = [c for c in categories if c["pinned"]]
    others = [c for c in categories if not c["pinned"]]
    matches = [d for c in pinned for d in by_category[c["name"]]]
    star, runners_up = _choose(matches, [d for c in others for d in by_category[c["name"]]])
    picked = {d["url"] for d in [star, *runners_up] if d}
    rest = {c["name"]: [d for d in by_category[c["name"]] if d["url"] not in picked] for c in others}
    quiet = _quiet_line([c for c in others if not by_category[c["name"]]])

    lead = star or deals[0]
    subject = _subject_line(lead, len(deals) - 1)
    if matches:
        subject = f"{lead['category']}: {subject}"
    preview = " ".join(f"{c['name']}: {_search_result(c, len(by_category[c['name']])).lower()}." for c in pinned)

    def build(per_category):
        rows = [_search_html(c, by_category[c["name"]], pictures, now, i == 0,
                             star if star in by_category[c["name"]] else None) for i, c in enumerate(pinned)]
        if star and star not in matches:
            rows.append(_section_html("Top deal", f'<div style="padding-top:12px">{_star_html(star, pictures, now)}</div>'))
        if runners_up:
            rows.append(_section_html("Also hot", _pair_html(runners_up, pictures, now)))
        for c in others:
            if rest[c["name"]]:
                rows.append(_section_html(c["name"], [
                    _deal_row(d, pictures, now, first=i == 0) for i, d in enumerate(rest[c["name"]][:per_category])
                ], c["source_url"]))
        if quiet:
            rows.append(f'<tr><td style="padding:22px 20px 0">{_paragraph(_esc(quiet))}</td></tr>')
        shown = len(matches) + len(picked - {d["url"] for d in matches}) + sum(len(d[:per_category]) for d in rest.values())
        return _page("new deal" if len(deals) == 1 else "new deals",
                     f"Here are the best {shown}." if shown < len(deals) else "", now, preview, rows, count=len(deals))

    text = [f"HIDDEN GEM DEALS\n{_plural(len(deals), 'new deal')}. {_when(now)}\n"]
    text += [_search_text(c, by_category[c["name"]], now) for c in pinned]
    for c in others:
        if by_category[c["name"]]:
            text.append(f"{c['name'].upper()}\n" + "\n".join(_deal_text(d, now) for d in by_category[c["name"]]))
    text += [quiet, "Prices come from hotukdeals posts and can change, so check the shop's page before you pay."]
    page = _fit(build)
    return Message(subject, "\n".join(text), page, pictures.used_in(page))


def alert(matches, categories, photos, now=None):
    """Sent between digests, as soon as a pinned search finds something. Only
    the searches with a match are in it."""
    now = now or uk_now()
    pictures = _Pictures(photos)
    by_category = {c["name"]: [d for d in matches if d["category"] == c["name"]] for c in categories}
    found = [c for c in categories if by_category[c["name"]]]
    star = matches[0]
    subject = f"{star['category']}: {_subject_line(star, len(matches) - 1)}"
    why = "This couldn't wait for your next email."
    rows = [_search_html(c, by_category[c["name"]], pictures, now, i == 0, star if star in by_category[c["name"]] else None)
            for i, c in enumerate(found)]
    page = _page("Found one" if len(matches) == 1 else f"Found {len(matches)}", why, now, why, rows,
                 when=f"You get an alert like this when a search finds something new. The full email comes every {EVERY}.")
    text = "\n".join([f"FOUND {len(matches)}\n{why} {_when(now)}\n",
                      *(_search_text(c, by_category[c["name"]], now) for c in found),
                      "Prices come from hotukdeals posts and can change, so check the shop's page before you pay."])
    return Message(subject, text, page, pictures.used_in(page))


def nothing_new(categories, photos, now=None):
    now = now or uk_now()
    pictures = _Pictures(photos)
    pinned = [c for c in categories if c["pinned"]]
    checked = f"{_plural(sum(c['listings_found'] for c in categories), 'deal')} checked, none worth sending."
    quiet = _quiet_line([c for c in categories if not c["pinned"]])
    rows = [_search_html(c, [], pictures, now, i == 0) for i, c in enumerate(pinned)]
    rows.append(f'<tr><td style="padding:22px 20px 0">{_paragraph(_esc(quiet))}</td></tr>')
    page = _page("Nothing new", checked, now, checked, rows)
    text = "\n".join([f"NOTHING NEW\n{checked} {_when(now)}\n",
                      *(_search_text(c, [], now) for c in pinned), quiet])
    return Message("Deal finder: nothing new this time", text, page, pictures.used_in(page))


def problem(problems, now=None):
    """`problems` is [(what, what went wrong)]."""
    now = now or uk_now()
    intro = "Some of the last check didn't work, so you may be missing deals."
    advice = ("If this is the first one of these, you can ignore it: a page was probably slow to load. If they keep "
              "coming, paste this email to Claude and ask it to investigate.")
    repo, run = os.environ.get("GITHUB_REPOSITORY"), os.environ.get("GITHUB_RUN_ID")
    log_url = f"https://github.com/{repo}/actions/runs/{run}" if repo and run else None
    items = []
    for i, (what, detail) in enumerate(problems):
        border = f"border-top:1px solid {LINE};" if i else ""
        what_html = f'<b class="ink" style="color:{INK}">{_esc(what)}:</b>'
        items.append(f'<tr><td class="line" style="{border}padding:12px 0;word-break:break-word">'
                     f"{_paragraph(f'{what_html} {_esc(detail)}')}</td></tr>")
    log = (f' <a href="{_esc(log_url)}" class="soft" style="color:{SOFT}">See the full log</a>.') if log_url else ""
    rows = [_section_html("What went wrong", items),
            _section_html("What to do", [f'<tr><td style="padding-top:8px">{_paragraph(_esc(advice) + log)}</td></tr>'])]
    text = "\n".join(["SOMETHING BROKE", intro, "", *(f"* {what}: {detail}" for what, detail in problems),
                      "", advice, *([f"Full log: {log_url}"] if log_url else [])])
    return Message(f"Deal finder problem: {', '.join(what for what, _ in problems)}", text,
                   _page("Something broke", intro, now, intro, rows, prices=False), {})
