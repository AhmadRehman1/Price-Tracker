# Hidden-Gem Deal Finder

`deal_finder.py` scans hotukdeals listings pages (e.g. the laptop or iPad
category) and flags anything that's cheap outright *or* steeply
discounted, even if you've never seen that exact listing before. Good
for "find me something good" browsing rather than tracking one specific
URL. It's also meant to catch deals already validated as genuinely good
by the hotukdeals community (its "temperature" heat score) — see
"Community-hot deals" below — though as of 2026-08-17 that signal is
confirmed not actually working yet (the data isn't in the page hotukdeals
sends back to a plain request), so in practice it's price/discount rules
doing all the work for now.

Runs free on GitHub Actions every 4 hours, UK time (00:00, 04:00, 08:00,
12:00, 16:00, 20:00) — no server, no laptop that has to stay on — and
emails you via `notify.py`.

> Earlier versions of this repo also had `check_prices.py`, a single-product
> URL watcher. It was never used (`products.json` stayed empty the whole
> time) and got deleted rather than left as dead code a future change might
> trip over. If you want that back — watching one exact product page and
> its price — say so and it's a small, self-contained script to re-add.

## Public or private repo?

Private is the better default here. Nothing in the code is secret (your
5 SMTP credentials live in encrypted GitHub Secrets either way, never in
the code itself), but `watch_categories.json` reveals things like your
budget and what you're shopping for — not sensitive, but no reason to make
it public either. GitHub Actions works exactly the same on a private repo,
and the free tier gives 2,000 Actions minutes/month — this workflow uses
well under a minute of real work per run, 6 times a day (plus 6 near-instant
skipped stub runs the DST-safe schedule fires and immediately exits), so
nowhere close to that limit.

To switch: repo page → **Settings** → scroll to the **Danger Zone** at
the bottom → **Change visibility** → **Make private**.

## Setup (10 minutes)

1. **Get an app password for email.** Alerts are sent over plain SMTP, so
   any provider works — Gmail is the easiest to set up:
   - Turn on 2-Step Verification on the Google account you'll send from
     (Google Account → Security → 2-Step Verification), if it isn't on already.
   - Go to [myaccount.google.com/apppasswords](https://myaccount.google.com/apppasswords),
     create one (name it "deal finder"), and copy the 16-character password.
   - Using a different provider (Outlook, iCloud, your own domain)? Same
     idea — you need an SMTP host, port, and an app-specific password;
     check that provider's "app passwords" or "SMTP" settings page.

2. **Create a new GitHub repo** (private is fine) and push these files to it.

3. **Add five secrets.** In the repo: Settings → Secrets and variables →
   Actions → New repository secret, for each of:
   - `SMTP_HOST` — `smtp.gmail.com` (for Gmail)
   - `SMTP_PORT` — `587`
   - `SMTP_USERNAME` — the email address you're sending from
   - `SMTP_PASSWORD` — the app password from step 1 (not your normal password)
   - `ALERT_EMAIL_TO` — the address you want alerts sent to (can be the same one)

4. **Check `watch_categories.json`** — it ships with a starting set of
   categories (see below); edit thresholds or add your own before or after
   the first run.

5. **Enable Actions** if prompted (Actions tab → "I understand, enable").
   The workflow runs automatically every 4 hours, UK time, or you can
   trigger it manually: Actions → Price Check → Run workflow.

## How it works

`deal_finder.py` reads `watch_categories.json` — a list of "categories"
to scan, each pointing at a hotukdeals page (e.g. a `/tag/laptop` or
`/search?q=...` page). Every run, it:

1. Fetches that page and finds every deal link on it (hotukdeals deal
   URLs all look like `/deals/<slug>-<id>`, so this works even if their
   page design changes).
2. Filters titles against your `include_keywords` / `exclude_keywords`.
3. Pulls the current price (and "was £X" original price, if shown) out
   of the deal's title/description text, plus its community "temperature"
   (heat score) if shown — see "Community-hot deals" below.
4. Flags it as a **gem** if it's cheap enough (`max_price`), discounted
   enough (`min_discount_percent`), **or** hot enough with the community
   (`min_temperature`) — any one qualifies, matching what you asked for.
5. For each gem, resolves the real retailer link (see below) so the
   email points at the actual product page, not just the hotukdeals
   discussion thread.
6. Collects every new gem found across **all** categories into one run,
   then sends a **single digest email** grouped by category — not one
   email per deal. Keeps your inbox readable as you add more categories.
   Remembers each URL it's already flagged, so the same listing won't
   appear in a future digest.

The digest is sent as a styled HTML email (deal "cards" with title,
retailer name, price, was-price/discount badge, heat badge when known,
and a "View at <retailer>" button, grouped and sorted best-discount-first
— highest community temperature as the tiebreak — within each category)
with a plain-text fallback part for clients that don't render HTML. Built
in `_render_html_digest`/`_render_text_digest`; `notify.py` just sends
whatever subject/body/html_body it's given.

### Community-hot deals

Every gem-qualifying rule up to this point (`max_price`,
`min_discount_percent`) needs a price threshold tuned in advance for
that specific category — which is exactly why watching something new
means adding a whole new category and calibrating it, rather than the
tool just knowing a good deal when it sees one. hotukdeals (and the
wider Pepper network it's part of — mydealz, dealabs, pepper.com) scores
every deal by community "temperature": upvotes minus downvotes, shown
next to the listing as e.g. `748°`. That's the same signal a person
would actually use browsing the site themselves — sort by hot, skim the
top — so `extract_temperature()` in `deal_finder.py` now pulls it out of
the same listing text already being scanned for prices, and any deal at
or above `min_temperature` (defaults to `DEFAULT_MIN_TEMPERATURE = 500`
for every category unless overridden) qualifies as a gem on its own,
even with no discount and regardless of `max_price`.

This is opt-out, not opt-in: it applies to every category — including
ones added later — unless that category sets its own `min_temperature`
(to tune the bar) or an unreachably high one like `999999` (to disable
it there). It's additive only: none of the existing price/discount rules
change, this is purely a third way to qualify.

**Honest caveat**: this environment (the one that built this feature)
has no outbound network access to hotukdeals.com — blocked by sandbox
egress policy — so `TEMPERATURE_RE` could not be checked against a real
page. It's built from the "N°" convention used across the whole Pepper
network and written to fail safe (no match → no temperature → this
signal just doesn't fire, everything else works exactly as before), but
it genuinely might not match hotukdeals' current markup. **Check the
very first live run's log** for a line like:

```
Temperature seen on 4 listing(s): 12° to 861°
```

If every category instead logs `No temperature ("N°") pattern matched
on this page.`, the regex needs adjusting for hotukdeals' actual markup
— paste that log line (or a snippet of the raw HTML around a deal's
heat score) to an AI coding assistant and ask it to fix `TEMPERATURE_RE`
in `deal_finder.py`. If temperatures *are* being found but
`DEFAULT_MIN_TEMPERATURE` (500) feels wrong once you've seen real
numbers — everything clearing it, or nothing ever getting close —
adjust that constant, or set `min_temperature` per category instead.

### Three kinds of email, so silence never has to be interpreted

Every run sends exactly one of these, never more than one:

1. **Digest** — the styled HTML one above, whenever there's at least one
   new gem.
2. **`Deal finder: no new gems this run`** — a short plain-text status
   ping, sent instead of the digest when nothing new qualified. Lists
   each category and how many listings it checked. This exists because
   a genuinely quiet run and a silently broken scraper used to look
   identical from the inbox: no email either way. Now "ran fine, found
   nothing" is visible too, not just assumed.
3. **`Deal finder health check failed`** — sent instead of #2 when
   something's actually wrong (see below), so you're not told "ran
   fine" on a run that didn't.

### Health checks — catching a break that doesn't crash

The scariest failure mode for something "fully unattended" isn't a
crash (GitHub Actions already surfaces that as a failed run) — it's
hotukdeals quietly changing its page markup, or GitHub's IP range
getting rate-limited. Either one makes the scraper find zero or
near-zero listings without ever raising an exception, which reads
identically to "quiet day, nothing new" unless something is watching
for it.

`process_category()` reports its own health each run: did the fetch
succeed, and how many raw listing links did it find *before* any
keyword/price filtering (all five categories normally return 10–30).
`check_scanner_health()` compares that against `LISTING_COUNT_FLOOR`
(3) and fires the `health check failed` email — with the raw
diagnostic (URL, HTTP error or listing count) so it can be pasted
straight to an AI assistant — if a category's fetch failed outright, or
it succeeded but returned suspiciously few listings.

This was the top recommendation from a 5-advisor LLM council run
against this project (`council-report-2026-08-14.html` /
`council-transcript-2026-08-14.md`), picked unanimously by peer review
over just scanning more categories — more coverage on a pipeline that
couldn't yet detect its own failure would only have added more surface
to the exact risk it hadn't addressed.

A follow-up council session (`council-report-2026-08-15.html` /
`council-transcript-2026-08-15.md`) checked whether that verdict — and
the rest of it — actually got followed through on. It hadn't, fully:
this file's `check_prices.py` deletion is a direct result of that
session's top action item.

That second session's other cheap, well-specified items have since
shipped too: the 6am/6pm schedule no longer drifts an hour during
BST (see "Too many/few alerts" in Troubleshooting), and the
`Laptop for Dad` category picked up the same accessory-exclusion
pattern the iPad categories already had (see `watch_categories.json`
below) — an audit item the council flagged but nobody had actually
done, checking whether the exact failure mode that mis-flagged a
£1.27 cleaning spray as a Kitchenware "gem" could happen elsewhere
too. It could have: nothing stopped a cheap 16GB USB stick or RAM
kit from clearing the laptop category's price bar the same way.

The council's third suggestion — mine the Actions run history for
free evidence on the IP-blocking risk before assuming it — has also
now been done, across all 21 runs to date: the health-check email has
never fired, hotukdeals.com has been fetched successfully every time,
and per-category listing counts are flat (Laptop for Dad steady at
30, Kitchenware at 29, the iPad categories 10–11) with no downward
trend. The one real failure in that history (run #3) was an unrelated
git bootstrap bug — `git-auto-commit-action` referencing a state
filename that didn't exist yet — fixed by the next run, nothing to do
with hotukdeals or GitHub's IP range. So: still genuinely untested
risk rather than a materialized one, which is a real (if early —
only 4 of those 21 runs were actual scheduled firings, the rest
manual dispatches during development) answer, not just an assumption.

One item from that session is still open by design, not oversight:
redefining "hidden gem" against accumulated price history instead of
trusting hotukdeals' community-typed "was" price. It needs a short
written spec (and a test fixture of saved sample HTML) before any code
changes, per the council's explicit "don't start coding until someone
writes that down" — rushing it is the same mistake that shipped
Kitchenware's bug in the first place. The other still-open item,
`deal_state.json` pruning, got partially addressed the same evening —
see below.

### 2026-08-16 evening: a live bug, then a push for more deals

The BST fix above shipped but sat unmerged on a feature branch for a
few hours — and GitHub Actions' `schedule` trigger only ever reads the
workflow file on the **default branch**, not whatever branch happens
to have the fix. So that evening's real digest still fired under the
*old* config, at 18:34 UTC — 19:34 BST, not 6pm — which is exactly what
the fix was for; it just hadn't gone live yet. Confirmed from the
Actions run log (`[+] Email sent: 1 hidden gem found across 1
category`, a Kitchenware air fryer), not guessed. Everything on the
branch got merged into `main` right after, so the fix is now live.

That prompted a broader ask: make the tool substantially better at
actually finding deals, not just at reporting the ones it already
caught reliably. Shipped the same evening:

- **The community-temperature ("hot deal") signal** described above —
  a new, price-independent way to qualify, live by default across
  every category.
- **Scan frequency: 2x/day → 6x/day** (every 4 hours UK local, same
  DST-safe mechanism as the schedule fix above) — deals can be gone
  within hours, so more frequent polling directly means catching more
  before they expire. Backed by the 21-run evidence above of zero
  throttling so far, not just assumed safe.
- **A real correctness bug fix in `deal_state.json`'s `seen_urls`
  cap** — the old code tracked seen URLs purely as a Python `set` and
  trimmed with `list(seen)[-500:]`, but set iteration order isn't
  insertion order, so that "keep the most recent 500" cap was actually
  evicting an arbitrary 500, not the oldest ones. Harmless while every
  category was nowhere near the cap (still true today), but a live bug
  waiting to happen exactly because frequency and category count both
  just went up. Now backed by an actual ordered list, so the cap keeps
  what it's supposed to. This is the practical half of the "pruning
  policy" item above — the correctness bug is fixed; a smarter
  *time-based* eviction policy (vs. today's flat count cap) is the part
  still open, and lower-stakes now that the cap is at least correct.
- **`test_deal_finder.py`** — 32 unit tests over the parsing, keyword
  matching, gem-evaluation, and state-trimming logic (including a
  regression test for the bug above, and for the original Kitchenware
  cleaning-spray failure mode), run automatically in CI (`Run tests`
  step) before every real scan. Worth being precise about what this is
  and isn't: it's built from hand-crafted fixtures, not saved real
  hotukdeals HTML — this environment can't reach hotukdeals.com to
  capture any — so it's a safety net against regressions in the code's
  own logic as future edits land, not a validation against live
  markup. That's still what `TEMPERATURE_RE` most needs (see
  "Community-hot deals" above) and unit tests can't provide it.

The price-history redefinition remains the one deliberately-deferred
item — still needs that written spec first.

### 2026-08-17: the temperature signal doesn't work (confirmed, not assumed) — and the real bottleneck was elsewhere

Two follow-ups once real runs started coming in under the new setup.

**`TEMPERATURE_RE` cannot work as built.** A `DEBUG_TEMPERATURE=1`
diagnostic run (see `debug_temperature_markup()` in `deal_finder.py`,
triggerable from the Actions tab's "Run workflow" panel) found **zero**
`°` characters anywhere in the raw HTML of any of the five category
pages. Not a formatting mismatch — the community temperature score
genuinely isn't in the server-rendered page hotukdeals sends back to a
plain HTTP request at all, almost certainly loaded in afterward by
client-side JavaScript the same way the "Get deal" button's real link
is (see "Retailer links" below). No regex fix closes that gap; getting
this signal working for real would mean executing the page's
JavaScript before reading it — a headless browser (e.g. Playwright),
not requests + BeautifulSoup. That's a real architecture change (slower
runs, a browser binary to install in CI, more moving parts) worth a
deliberate decision, not something to bolt on reactively — so
`min_temperature`/`DEFAULT_MIN_TEMPERATURE` are left in place (harmless
— they just never fire) rather than ripped out, pending that decision.

**The actual reason for "still only 1 offer" was tuning, not the
temperature signal.** With temperature contributing nothing, gems were
only ever coming from the original price/discount rules — and across
several days on the new 6x/day schedule, only one had fired (a
Kitchenware air fryer). `min_discount_percent: 25` on `Laptop for Dad`
and `min_discount_percent: 30` / `max_price: 50` on `Kitchenware` were
the likely bottleneck: 25-30% off is a steep bar for either category
(laptop margins are thin outside major sale events; £50 excludes most
kitchen appliances outright, air fryers and coffee machines included).
Loosened both: `Laptop for Dad` to `max_price: 500` /
`min_discount_percent: 15`, `Kitchenware` to `max_price: 65` /
`min_discount_percent: 20`. Left the iPad categories and `Promotions`
untouched — their thresholds were calibrated against real observed
retailer price clusters (see "watch_categories.json" below), and
`Promotions` is inherently a low-frequency category by design (promo
events are just infrequent), not a tuning problem. Watch the digest
volume over the next few days and adjust further from there — these
two numbers are a reasoned first move, not a final answer.

**On "switch to Playwright Stealth + residential proxies + a paid
scraping API"**, raised the same day: not adopted, for reasons worth
recording rather than just declining silently. hotukdeals.com itself
isn't blocking this project — zero 403s or CAPTCHAs across 20+ real
Actions runs, including right after this evening's changes — so
"stealth" specifically to evade *its* bot detection has no problem to
solve. The actual anti-bot wall that exists (Currys/Argos/AO.com
returning 403 to automated requests, John Lewis timing out) was already
found and already worked around, differently: `resolve_retailer_link()`
never scrapes a retailer's page content at all, it just follows
hotukdeals' own redirect and reads the resulting URL — so retailer
bot-detection never gets a request to react to in the first place.
Residential proxies and third-party scraping APIs (ScraperAPI,
ScrapingBee, Crawlbase, etc.) also aren't meaningfully free at any real
usage volume, which conflicts directly with this project's explicit
zero-budget design goal — a cost worth taking on knowingly if ever
needed, not defaulting into. If browser rendering is wanted specifically
to fix the temperature signal above, that's a narrower, legitimate ask
(execute the page's JS, no evasion or proxies needed since nothing here
is actually blocking this project) — a real option, just a separate
decision from "add stealth infrastructure."

### Retailer links

hotukdeals' own "Get deal" button has no static link in the page HTML —
the real destination is only resolved by their own JavaScript at click
time, presumably to protect their affiliate tracking. Direct scraping of
retailer sites isn't an option either: Currys, Argos, and AO.com all
return `403 Forbidden` to plain automated requests (standard bot
detection), and John Lewis just times out — confirmed by testing all
four directly. None of that blocks real browser traffic, only
script-like requests, which is exactly what a GitHub Actions runner is.

What *does* work: each hotukdeals deal page embeds a small hydration
JSON blob in its raw HTML (no JavaScript execution needed to see it)
containing `merchantName` (e.g. `"Currys"`) and
`linkCloakedItemMainButton` — a link to
`hotukdeals.com/visit/threadmain/<id>`, which is a genuine stateless
HTTP redirect (confirmed with `fetch(..., {redirect: 'manual'})`
returning `opaqueredirect`, and by requesting it fresh with no cookies
or referrer and landing on the real retailer page both times). So for
every gem, `resolve_retailer_link()` in `deal_finder.py`:

1. Fetches the deal's own hotukdeals page (one extra request).
2. Regex-extracts `merchantName` and the cloaked `/visit/` URL from the
   embedded JSON.
3. Follows that URL with `requests.get(..., allow_redirects=True)` and
   reads `response.url` — the real retailer product page, affiliate
   tracking params and all.

If any step fails — page fetch error, the JSON shape changes, redirect
times out — it falls back to linking to the hotukdeals thread instead
of leaving a broken or missing link. You'll see `retailer link resolved`
or `couldn't resolve a retailer link` printed per gem in the run log
either way. This only runs for deals that already passed the
keyword/price filter, not all 30-ish links on a page, so it's a small,
bounded number of extra requests per run.

This is a second, independent fetch path with its own way to break
silently — hotukdeals renaming `merchantName`/
`linkCloakedItemMainButton`, or blocking that specific request — and
for a while nothing was watching it: the health check above only
looked at the main listings scrape, so a fully broken resolver would
just degrade every link back to the hotukdeals thread forever without
ever tripping an alert. `check_scanner_health()` now also fires if
*every* gem in a run failed to resolve a retailer link (with at least
3 gems, to rule out one-off per-listing misses rather than a real
break), folded into the same `Deal finder health check failed` email
rather than a new one.

One thing this does *not* change: prices themselves are still parsed
from hotukdeals' community-written text (see "A note on accuracy"
below) — only the link destination is now the real retailer, not the
accuracy of the price shown in the email.

### watch_categories.json

```json
[
  {
    "name": "Laptop for Dad",
    "source_url": "https://www.hotukdeals.com/tag/laptop",
    "include_keywords": ["16gb"],
    "exclude_keywords": ["refurb", "refurbished", "preowned", "pre-owned", "renewed", "ram stick", "ram kit", "ram upgrade", "memory stick", "memory upgrade", "sodimm", "usb stick", "usb flash drive", "flash drive", "sd card", "memory card", "external hard drive", "external ssd", "external drive", "laptop bag", "laptop case", "laptop sleeve", "laptop stand", "cooling pad", "screen protector"],
    "max_price": 500,
    "min_discount_percent": 15,
    "currency": "£"
  },
  {
    "name": "iPad (base)",
    "source_url": "https://www.hotukdeals.com/tag/ipad",
    "include_keywords": [],
    "exclude_keywords": ["refurb", "refurbished", "preowned", "pre-owned", "renewed", "case", "cover", "keyboard", "pencil", "screen protector", "ipad air", "ipad pro", "ipad mini", "gift card", "trade-in", "trade in", "student discount", "cashback", "voucher"],
    "max_price": 380,
    "min_discount_percent": 1,
    "currency": "£"
  },
  {
    "name": "iPad Air",
    "source_url": "https://www.hotukdeals.com/tag/ipad",
    "include_keywords": ["ipad air"],
    "exclude_keywords": ["refurb", "refurbished", "preowned", "pre-owned", "renewed", "case", "cover", "keyboard", "pencil", "screen protector", "gift card", "trade-in", "trade in", "student discount", "cashback", "voucher"],
    "max_price": 580,
    "min_discount_percent": 1,
    "currency": "£"
  },
  {
    "name": "Promotions",
    "source_url": "https://www.hotukdeals.com/tag/ipad",
    "include_keywords": ["gift card", "trade-in", "trade in", "student discount", "cashback", "voucher"],
    "exclude_keywords": ["refurb", "refurbished", "preowned", "pre-owned", "renewed"],
    "max_price": 500,
    "min_discount_percent": 101,
    "currency": "£"
  },
  {
    "name": "Kitchenware",
    "source_url": "https://www.hotukdeals.com/tag/kitchen-appliances",
    "include_keywords": [],
    "exclude_keywords": ["refurb", "refurbished", "preowned", "pre-owned", "renewed", "ice cream", "cleaner", "cleaning", "descaler", "replacement", "spare part", "spare parts"],
    "max_price": 65,
    "min_discount_percent": 20,
    "currency": "£"
  }
]
```

`include_keywords` works as **AND across categories, OR within one
category's list** — right now there's only one required keyword
(`16gb`), so a deal must mention "16GB" somewhere in its title to match
at all. `exclude_keywords` is an instant reject: any of those words
anywhere in the title (case-insensitive) drops the listing, which is
how refurbished/preowned/renewed units get filtered out even if they
otherwise fit the RAM and price criteria. Add or remove words from
either list as your criteria change — for example, add `"macbook"` or
`"chromebook"` to `exclude_keywords` if you want Windows laptops only.

The iPad tag page mixes every model together, and Apple's June 2026 UK
price rise (£100–£200 across the board) pushed the base iPad to £429 —
above the old £400 ceiling this category used to use, which meant it had
basically stopped catching anything. A single budget/discount pair can't
sensibly cover a £429 base iPad and an £819+ iPad Pro, so iPad, iPad
Air, and promotional offers are three separate categories that all watch
the same `/tag/ipad` page:

- **iPad (base)** — `exclude_keywords` rules out "ipad air"/"ipad
  pro"/"ipad mini" (as well as the usual accessory listings) so only the
  entry-level line is considered. `min_discount_percent` is set to `1`
  — effectively "any discount at all counts" — rather than some
  specific percentage, because steep percentage cuts basically never
  happen on Apple gear; requiring a real discount threshold just meant
  this category never fired. `max_price` (£380) is doing the actual
  work as the "good price" signal: the base iPad's RRP is £429, and
  real UK retailer prices for it currently run £334–£347, so £380 sits
  comfortably inside that real range without being so low it excludes
  genuine deals.
- **iPad Air** — `include_keywords: ["ipad air"]` targets that line
  specifically. Same `min_discount_percent: 1` reasoning as above. Apple
  refreshed the 11" Air (M4) with a UK RRP of £749 — up sharply from the
  £599 this category was originally calibrated against — but real
  third-party retailer prices haven't followed RRP up; they currently
  cluster £547–£577. `max_price` (£580) is set just above that real
  cluster, not off the new RRP, so it still means "a genuinely good
  price" rather than "any price below an inflated list price."
- **Promotions** — a different *kind* of deal entirely: not a
  discounted product, but things like "Up to £120 Gift Card with
  Qualifying MacBook or iPad Purchase". These get flagged separately
  rather than folded into "iPad (base)" (which is where they used to
  land, misleadingly, since the price-extraction regex reads the £120
  gift-card value as if it were an iPad's price — see the accuracy note
  below). `min_discount_percent: 101` is deliberately unreachable
  (>100%) since a discount percentage doesn't really apply to a
  gift-card promo; `max_price: 500` is just a generous ceiling so
  basically any matching promo gets through — the real filter here is
  the keyword list, not the price logic. Named generically rather than
  "Apple Promotions" since the same pattern (gift card / trade-in /
  student discount keywords, generous price ceiling) works for any
  retailer's promo — it's just scoped to the `/tag/ipad` page for now,
  same as the categories above it. Point `source_url` at a different
  tag/search page (or add another `Promotions`-style category for it)
  to catch other companies' special offers.

iPad Pro and iPad Mini are both deliberately excluded from every
category (not interested in either model) — Pro/Mini are kept in
`iPad (base)`'s `exclude_keywords` purely so those listings don't get
misjudged against the base-model's price bar, but neither is included
anywhere, so they never get flagged. Add `"ipad pro"` or `"ipad mini"`
to `iPad Air`'s `include_keywords` (and give it a category of its own,
same pattern as above) if that changes.

Both `iPad (base)` and `iPad Air` also exclude the same promo-signaling
keywords (`"gift card"`, `"trade-in"`, etc.) as `Promotions` includes,
so a given listing lands in exactly one of the three categories, never
more than one.

The two-word phrases (`"ipad air"`, `"ipad pro"`) are deliberate rather
than bare `"air"`/`"pro"` — bare `"pro"` would false-match unrelated
text like "Apple Pencil **Pro**" or "**pro**tective case".

One thing worth knowing, seen when checking real listings on the tag
page while building this: titles are sometimes promotional rather than
a single priced product, and the price-extraction regex has no way to
tell a gift-card value apart from a genuine iPad price — which is
exactly why `Promotions` exists as its own category now instead of
letting that ambiguity contaminate the price-based ones. This is the
same regex-on-community-text limitation described in "A note on
accuracy" below — always click through before buying.

Adjust the `max_price`/`min_discount_percent` pairs any time Apple's
pricing shifts again, or if you decide you only care about one tier —
just delete the other category's object from the array.

Worth knowing: because `min_discount_percent: 1` and `max_price` are
still combined with OR (see "How it works" above), a listing with a
*trivial* discount well above `max_price` — say £745 marked down 1%
from a £750 "was" price, nowhere near the £580 ceiling — would still
get flagged on the discount rule alone, which is the "token discount on
an overpriced listing" failure mode this whole change was meant to
avoid on the price side. It's a real edge case in the logic, not just
theoretical, but checking current live listings on `/tag/ipad` found
zero with any "was" price at all, so it isn't actually firing today.
Tightening this would mean making the discount rule price-aware only
for these categories, which is a bigger change than "any discount
counts" — left alone for now, flagged here so it isn't a surprise if it
ever does trigger.

### Kitchenware

`/tag/kitchen-appliances` is a genuinely broad category — coffee
machines, air fryers, cookware sets, kettles, toasters, pizza ovens —
spanning maybe £15 to £400+, which rules out a single sensible price
ceiling the way the laptop/iPad categories use one. This category
leans on `min_discount_percent` (20%, originally 30% — lowered on
2026-08-17 after 30% turned out to be too steep a bar in practice, see
that date's section above) as the primary signal instead — a real
percentage off means roughly the same thing regardless of whether the
item's a £20 kettle or a £250 coffee machine. `max_price` (£65,
originally £50, same date/reason) is a secondary "cheap enough
outright" catch for small appliances, not the main filter. `"ice
cream"` is excluded — already own a Ninja Creami, no need for another
ice cream maker.

The "cheap outright" rule has a real failure mode worth knowing
about: with no `include_keywords` requiring the listing to actually
*be* an appliance, a genuinely cheap non-appliance — a cleaning spray,
a descaler, a replacement part — clears that price bar trivially and
gets flagged as a "gem" even though it's not one. Caught live: an
"Elbow Grease Air Fryer Cleaner Spray" at £1.27 got flagged this way
on the first real run. `"cleaner"`, `"cleaning"`, `"descaler"`,
`"replacement"`, and `"spare part(s)"` are now excluded for this
reason — not an exhaustive list, just what's been seen in practice so
far. If another category of accessory/consumable slips through,
add it here the same way.

### Using it for other items

Add another object to the array with a different `source_url`. hotukdeals
has a `/tag/<category>` page for most product types (e.g.
`/tag/keyboards`, `/tag/headphones`), and `/search?q=<term>` works the
same way for anything without a dedicated tag — both use the same link
pattern the scanner looks for, so no code changes are needed.

### A note on accuracy

This reads titles/descriptions written by hotukdeals community members,
not structured retailer data — so price extraction is regex-based and
occasionally a listing will be skipped or misread (e.g. bundle deals
with multiple prices). It errs toward under-alerting rather than
spamming: if it can't confidently find a price, it just won't flag that
listing. Always click through and check the actual retailer price
before buying.

`nearby_text()` (the function that walks up from a deal's link to find
the text containing its price) used to stop climbing as soon as it hit
any ancestor element whose text was over 40 characters — regardless of
whether that text actually contained a price. Real hotukdeals titles
are routinely 60–130+ characters on their own, so in practice this
usually returned right at the title, one level before ever reaching the
element that holds the price. Checked against live listings across two
category pages, this was silently missing the price on roughly 90% of
`/tag/ipad` listings and 93% of `/tag/laptop` listings — a bug that
predates this iPad change and affects every category, not just iPad.
Fixed by preferring the first ancestor containing "£" over merely being
long, within the same 4-level climb limit as before (climbing further
starts pulling in the shared container that wraps every deal on the
page, which would mix in other listings' prices).

`extract_temperature()` (see "Community-hot deals" above) reuses that
same `nearby_text()` output rather than doing its own separate DOM walk
— deliberately, to avoid a second full climb per listing — which means
it inherits this exact same cross-contamination risk, just for heat
scores instead of prices: on a page where a listing's own container is
thin enough that climbing has to reach a shared ancestor, the
temperature (like the price) can end up borrowed from a *different*
nearby listing rather than the one being evaluated. Caught during
development with a synthetic HTML fixture that deliberately under-nests
listings — not confirmed either way against real hotukdeals markup,
which the "temperature seen" log line and this section's price-mixing
history both suggest is more deeply nested than that fixture, but worth
knowing about if a "hot deal" gem's temperature ever looks implausible
for its actual listing.

## Troubleshooting

- **Blocked/CAPTCHA'd**: some sites (especially Amazon on repeated automated
  hits) may occasionally block the scraper. If a category errors out, it's
  skipped for that run and retried next time — it won't crash the others.
- **Too many/few alerts**: the workflow fires every 4 hours at fixed UK
  local times (00:00, 04:00, 08:00, 12:00, 16:00, 20:00) year-round —
  since cron itself is UTC-only and can't follow the BST/GMT clock
  change, `.github/workflows/price-check.yml` schedules 12 UTC firings
  (`0 0,3,4,7,8,11,12,15,16,19,20,23 * * *`, covering both DST offsets'
  mappings of those 6 local times) and a "Check UK local time" step
  skips the 6 that aren't actually one of those hours in
  `Europe/London` right now, so only 6 runs a day do real work either
  way. To change the times/frequency, or run on a plain interval instead
  (no DST-awareness needed), replace the cron line and the `target` list
  in the "Check UK local time" step — an interval schedule like
  `0 */6 * * *` doesn't need the local-time gate at all, since it isn't
  trying to hit fixed wall-clock times.
- **No email arriving**: check the Actions run's **summary page** first — a
  missing secret or failed SMTP send shows up there as a yellow/red
  annotation (`notify.py` names exactly which secret is missing, or the
  underlying connection/login error), not just buried in the step log.
  Both connection failures (bad host, DNS, timeout) and SMTP-level failures
  (bad login, rejected send) are caught — neither crashes the run, so other
  categories still get checked either way. Double check you used
  an **app password**, not your normal account password — most providers
  reject plain passwords for SMTP.
