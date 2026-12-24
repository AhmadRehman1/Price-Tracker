"""
The three emails deal_finder.py sends: the deals digest, the "nothing new"
note and the problem report. Each function returns a Message. Nothing here
touches the network or SMTP, so every email can be tested and previewed offline.

The look is a UK supermarket reduced sticker: black on yellow, used only for
the header and for prices that meet the search. A price that doesn't (the
"closest" deal in a pinned search) gets a grey label instead.

Mail apps aren't browsers, so this file sticks to a few rules:
- Tables and inline styles only. The <style> block adds dark mode and stops
  iOS turning dates into blue links; the email still works where it's stripped.
- Nothing loads from the internet. Photos travel inside the message as cid:
  images. An earlier design loaded a web font and was marked as spam.
- Gmail hides everything past about 102KB of HTML. The previous design reached
  133KB, so its last categories were never seen. _fit() keeps this one under.
"""

import html
import os
import re
from datetime import datetime, timezone
from typing import NamedTuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

# Leaves room for the few percent that encoding the message adds.
MAX_HTML_BYTES = 92_000

# How many of the hottest deals lead the email, and how many deals there must
# be before picking some out is worth it.
TOP_PICKS = 3
MIN_DEALS_FOR_TOP_PICKS = 8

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
</style>
<style>
@media (prefers-color-scheme:dark){
.page{background:#0C0D10!important}
.card{background:#17191D!important}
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


def _search_status(search, found):
    """One plain sentence on how a pinned search went."""
    if not search["fetch_ok"]:
        return "Couldn't check this one. The page didn't load."
    limit = f"at {money(search['currency'], search['max_price'])} or less"
    if search["min_ram_gb"]:
        limit += f" with {search['min_ram_gb']}GB RAM or more"
    checked = f"{_plural(search['listings_found'], 'deal')} checked."
    return f"{found} new {limit}. {checked}" if found else f"Nothing new {limit}. {checked}"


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


def _photo_html(deal, cids, box):
    """The photo centred in a white square, sized by hand because mail apps
    don't agree on object-fit. Photos are nearly always on white already."""
    photo = deal["photo"]
    cid = cids.get(photo["url"]) if photo else None
    if not cid:
        return (f'<table role="presentation" cellpadding="0" cellspacing="0"><tr><td class="label blank" width="{box}" '
                f'height="{box}" align="center" style="background:{LINE};border-radius:6px;color:#8A919C;'
                f'font:800 {box // 3}px/1 Arial,sans-serif">{_esc(deal["currency"])}</td></tr></table>')
    scale = box / max(photo["width"], photo["height"])
    width, height = max(1, round(photo["width"] * scale)), max(1, round(photo["height"] * scale))
    left, top = (box - width) // 2, (box - height) // 2
    return (f'<img src="cid:{cid}" width="{width}" height="{height}" alt="" style="display:block;border:0;'
            f'background:#fff;border-radius:6px;padding:{top}px {box - width - left}px {box - height - top}px {left}px">')


def _deal_row(deal, cids, now, first=False, big=False, over=None):
    """One deal as a table row: photo, then title, price and where it's from.
    `over` marks a near miss: grey label, and says how far over budget it is."""
    box = 96 if big else 72
    name, details = split_title(deal["title"])
    shop, post = _esc(deal["link_url"]), _esc(_short_post_url(deal["url"]))
    shop_name = _esc(deal["retailer_name"] or "hotukdeals")

    if deal["price"]:
        price = (f'{_label(money(deal["currency"], deal["price"]), 23 if big else 19, grey=bool(over))}'
                 f'&nbsp; at <u>{shop_name}</u>')
    else:
        price = f"No price given, see <u>{shop_name}</u>"

    lines = [_esc(line) for line in (over, _saving(deal)) if line]
    if deal["voucher_code"]:
        lines.append(f'Use code <span class="ink" style="border:1px dashed #9AA1AC;border-radius:3px;padding:0 5px;'
                     f'color:{INK};font:600 13px/18px {CODE_FONT}">{_esc(deal["voucher_code"])}</span>')
    elif deal["needs_code"]:
        lines.append("Needs a code, shown on the hotukdeals post")
    note, warn = shop_price_note(deal)
    if note:
        lines.append(f'<span class="warn" style="color:{WARN}">{_esc(note)}</span>' if warn else _esc(note))
    heat = f'{deal["temperature"]:,.0f}° on hotukdeals' if deal["temperature"] is not None else "hotukdeals post"
    posted = age(deal["posted_at"], now)
    lines.append(f'<a href="{post}" class="soft" style="color:{SOFT}">{heat}</a>' + (f", {posted}" if posted else ""))

    details = f' <span class="soft" style="color:{SOFT};font-weight:400">{_esc(details)}</span>' if details else ""
    border = "" if first else f"border-top:1px solid {LINE};"
    size = "font-size:17px;line-height:22px" if big else "font-size:15px;line-height:20px"
    return (
        f'<tr valign="top"><td width="{box + 14}" style="padding:14px 0">'
        f'<a href="{shop}" style="text-decoration:none">{_photo_html(deal, cids, box)}</a></td>'
        f'<td class="line" style="{border}padding:13px 0 14px;font:400 14px/20px {FONT}">'
        f'<a href="{shop}" class="ink" style="color:{INK};text-decoration:none">'
        f'<span style="font-weight:600;{size}">{_esc(name)}{details}</span><br>'
        f'<span style="display:inline-block;padding-top:7px">{price}</span></a>'
        f'<div class="soft" style="color:{SOFT};font-size:13px;line-height:19px;padding-top:5px">{"<br>".join(lines)}</div>'
        f"</td></tr>"
    )


def _table(rows):
    return f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0">{"".join(rows)}</table>'


def _heading(text, size=22):
    return (f'<h2 class="label ink" style="margin:0;color:{INK};font:800 {size}px/{size + 4}px Arial,sans-serif">'
            f"{_esc(text)}</h2>")


def _paragraph(text, style=""):
    return f'<p class="soft" style="margin:0;color:{SOFT};font:400 14px/20px {FONT};{style}">{text}</p>'


def _search_html(search, deals, cids, now, first):
    """A pinned search. Always shown, so no match is an answer, not a silence."""
    rows = [_deal_row(d, cids, now, first=i == 0) for i, d in enumerate(deals)]
    status = _paragraph(_esc(_search_status(search, len(deals))), "padding-top:2px")
    if not deals and search["closest"]:
        status += _paragraph("The closest right now:", "padding-top:10px")
        rows = [_deal_row(search["closest"], cids, now, first=True, over=_over_budget(search["closest"], search))]
    border = "" if first else f"border-top:1px solid {LINE};"
    return (f'<tr><td class="panel" style="background:{PANEL};padding:0 20px"><div class="line" '
            f'style="{border}padding:18px 0 {4 if rows else 18}px">{_heading(search["name"])}{status}'
            f'{_table(rows) if rows else ""}</div></td></tr>')


def _section_html(title, rows, more_url=None):
    more = ""
    if more_url:
        more = (f'<td align="right" valign="bottom" style="font:400 13px/20px {FONT}">'
                f'<a href="{_esc(more_url)}" class="soft" style="color:{SOFT}">See more</a></td>')
    return (f'<tr><td style="padding:26px 20px 0"><div class="rule" style="border-top:3px solid {INK};padding-top:10px">'
            f'{_table([f"<tr><td>{_heading(title)}</td>{more}</tr>"])}{_table(rows)}</div></td></tr>')


def _page(headline, subline, now, preview, rows, prices=True):
    """The frame all three emails share. `preview` is the grey text an inbox
    shows after the subject; the invisible padding stops body text joining it."""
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
        f"<title>{_esc(headline)}</title>{HEAD_CSS}</head>"
        f'<body class="page" style="margin:0;padding:0;background:{PAGE};-webkit-text-size-adjust:100%">'
        f'<div style="display:none;max-height:0;overflow:hidden">{_esc(preview)}{"&#847;&zwnj;&nbsp;" * 60}</div>'
        f'<table role="presentation" class="page" width="100%" cellpadding="0" cellspacing="0" style="background:{PAGE}">'
        '<tr><td class="outer" align="center">'
        '<table role="presentation" class="card" width="600" cellpadding="0" cellspacing="0" '
        f'style="width:100%;max-width:600px;background:{CARD};text-align:left">'
        f'<tr><td style="background:{YELLOW};padding:22px 20px 20px">'
        f'<h1 class="label" style="margin:0;color:{INK};font:800 34px/36px Arial,sans-serif">{_esc(headline)}</h1>'
        f'<p style="margin:0;padding-top:4px;color:{INK};font:400 15px/20px {FONT}">{_esc(subline)}<br>{_when(now)}</p></td></tr>'
        f'{"".join(rows)}'
        f'<tr><td style="padding:26px 20px 30px"><div class="line" style="border-top:1px solid {LINE};padding-top:16px">'
        + (_paragraph("Prices come from hotukdeals posts and can change or run out, so check the shop's page before "
                      "you pay. Degrees are hotukdeals votes: the higher, the more people rate the deal.",
                      "font-size:13px;padding-bottom:8px") if prices else "")
        + _paragraph(f"Your deal finder checks twice a day.{settings}", "font-size:13px")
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
    facts = [over, _saving(deal), code, shop_price_note(deal)[0], heat, age(deal["posted_at"], now).capitalize()]
    return (f"* {' '.join(deal['title'].split())}\n"
            f"  {'. '.join([price + where, *(f for f in facts if f)])}.\n"
            f"  {deal['link_url']}\n")


def _search_text(search, deals, now):
    lines = [search["name"], _search_status(search, len(deals)), ""]
    lines += [_deal_text(d, now) for d in deals]
    if not deals and search["closest"]:
        lines += ["The closest right now:", _deal_text(search["closest"], now, _over_budget(search["closest"], search))]
    return "\n".join(lines)


# --- The three emails -------------------------------------------------------

def _content_ids(photos):
    return {url: f"p{i}@deals" for i, url in enumerate(photos)}


def _used_images(page, cids, photos):
    """{content id: bytes} for the photos in the finished page. Mail apps list
    any that aren't used as attachments."""
    return {cid: photos[url] for url, cid in cids.items() if f'"cid:{cid}"' in page}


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


def _top_picks(deals):
    """The hottest priced deals, one per category, once there are plenty."""
    if len(deals) < MIN_DEALS_FOR_TOP_PICKS:
        return []
    picks = []
    for deal in sorted(deals, key=lambda d: -(d["temperature"] or 0)):
        if deal["price"] and deal["category"] not in {p["category"] for p in picks}:
            picks.append(deal)
    return picks[:TOP_PICKS]


def digest(deals, categories, photos, now=None):
    """`deals` in the order to show them; `categories` is one health entry per
    category, as returned by process_category; `photos` is {url: jpeg_bytes}."""
    now = now or uk_now()
    cids = _content_ids(photos)
    unique = {}
    for deal in deals:  # the same post can turn up in two categories
        unique.setdefault(deal["url"], deal)
    deals = list(unique.values())
    by_category = {c["name"]: [d for d in deals if d["category"] == c["name"]] for c in categories}
    pinned = [c for c in categories if c["pinned"]]
    others = [c for c in categories if not c["pinned"]]
    picks = _top_picks([d for c in others for d in by_category[c["name"]]])
    rest = {c["name"]: [d for d in by_category[c["name"]] if d not in picks] for c in others}
    quiet = _quiet_line([c for c in others if not by_category[c["name"]]])
    matches = [d for c in pinned for d in by_category[c["name"]]]

    if matches:
        subject = f"{matches[0]['category']}: {_subject_line(matches[0], len(deals) - 1)}"
    else:
        lead = max(deals, key=lambda d: (bool(d["price"]), d["temperature"] or 0))
        subject = _subject_line(lead, len(deals) - 1)
    preview = " ".join(f"{c['name']}: {_search_status(c, len(by_category[c['name']]))}" for c in pinned)

    def build(per_category):
        shown = len(picks) + sum(len(d[:per_category]) for d in rest.values()) + len(matches)
        count = _plural(len(deals), "new deal") + (f", best {shown} shown" if shown < len(deals) else "")
        rows = [_search_html(c, by_category[c["name"]], cids, now, i == 0) for i, c in enumerate(pinned)]
        if picks:
            rows.append(_section_html("Hottest deals", [
                _deal_row(d, cids, now, first=i == 0, big=True) for i, d in enumerate(picks)]))
        for c in others:
            if rest[c["name"]]:
                rows.append(_section_html(c["name"], [
                    _deal_row(d, cids, now, first=i == 0) for i, d in enumerate(rest[c["name"]][:per_category])
                ], c["source_url"]))
        if quiet:
            rows.append(f'<tr><td style="padding:22px 20px 0">{_paragraph(_esc(quiet))}</td></tr>')
        return _page("Hidden Gem Deals", count, now, preview, rows)

    text = [f"HIDDEN GEM DEALS\n{_plural(len(deals), 'new deal')}. {_when(now)}\n"]
    text += [_search_text(c, by_category[c["name"]], now) for c in pinned]
    for c in others:
        if by_category[c["name"]]:
            text.append(f"{c['name'].upper()}\n" + "\n".join(_deal_text(d, now) for d in by_category[c["name"]]))
    text += [quiet, "Prices come from hotukdeals posts and can change, so check the shop's page before you pay."]
    page = _fit(build)
    return Message(subject, "\n".join(text), page, _used_images(page, cids, photos))


def nothing_new(categories, photos, now=None):
    now = now or uk_now()
    cids = _content_ids(photos)
    pinned = [c for c in categories if c["pinned"]]
    checked = f"{_plural(sum(c['listings_found'] for c in categories), 'deal')} checked, none new and good enough to send."
    quiet = _quiet_line([c for c in categories if not c["pinned"]])
    rows = [_search_html(c, [], cids, now, i == 0) for i, c in enumerate(pinned)]
    rows.append(f'<tr><td style="padding:22px 20px 0">{_paragraph(_esc(quiet))}</td></tr>')
    page = _page("Nothing new this time", checked, now, checked, rows)
    text = "\n".join([f"NOTHING NEW THIS TIME\n{checked} {_when(now)}\n",
                      *(_search_text(c, [], now) for c in pinned), quiet])
    return Message("Deal finder: nothing new this time", text, page, _used_images(page, cids, photos))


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
    text = "\n".join(["THE DEAL FINDER HAD A PROBLEM", intro, "", *(f"* {what}: {detail}" for what, detail in problems),
                      "", advice, *([f"Full log: {log_url}"] if log_url else [])])
    return Message(f"Deal finder problem: {', '.join(what for what, _ in problems)}", text,
                   _page("The deal finder had a problem", intro, now, intro, rows, prices=False), {})
