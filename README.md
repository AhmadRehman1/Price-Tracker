# Hidden-Gem Deal Finder

`deal_finder.py` scans hotukdeals listings pages (e.g. the laptop or gaming
category) and flags anything that's cheap outright *or* steeply
discounted, even if you've never seen that exact listing before. Good
for "find me something good" browsing rather than tracking one specific
URL. It's also meant to catch deals already validated as genuinely good
by the hotukdeals community (its "temperature" heat score) — see
"Community-hot deals" below — though as of 2026-08-17 that signal is
confirmed not actually working yet (the data isn't in the page hotukdeals
sends back to a plain request), so in practice it's price/discount rules
doing all the work for now. Each flagged gem also gets its retailer's own
live price checked against what hotukdeals claims, via a real headless
browser — see "Retailer price verification".

Emails you every 2 days, plus an alert within hours when a pinned search finds
something, free on GitHub Actions — no server, no laptop that has to stay on.
("Free"
with one optional exception — see
"Retailer price verification" for the one piece of this project with any
real, if likely small, recurring cost, and it's off unless you turn it on.)

> Earlier versions of this repo also had `check_prices.py`, a single-product
> URL watcher. It was never used (`products.json` stayed empty the whole
> time) and got deleted rather than left as dead code a future change might
> trip over. If you want that back — watching one exact product page and
> its price — say so and it's a small, self-contained script to re-add.

## December 2026: what broke, and Dad's searches

**Read this before the older notes below; where they disagree, this wins.**

- **The schedule skipped itself.** Runs only did work if the UK clock read
  exactly 6am/6pm. GitHub started firing them hours late in late August, so
  almost every run did nothing and still showed green. The check is gone.
- **hotukdeals changed its pages.** Listings no longer contain deal links,
  so runs found 0 deals. `extract_threads()` now reads the JSON embedded in
  each card, which gives exact prices, expiry and a working community
  temperature. The old link scraping remains as a fallback.
- **Good shop links were dropped.** Shops like Currys answer scripts with
  403, which was treated as a dead page. Only truly dead pages are now.
- **A failed email lost its deals.** They're now retried on the next run.

Dad's two categories come first in `watch_categories.json`:

- **Laptop for Dad**: at least 16GB RAM, £400 at most, refurbished allowed,
  sorted by CPU and storage. The CPU score is a rough guide read from the
  title, not a benchmark.
- **Small iPhone for Dad**: iPhone 13 mini, 12 mini or SE, £300 at most.
  There is no iPhone 14 mini; the 13 mini was the last one.

The iPad categories (`iPad (base)`, `iPad Air` and `Promotions`, which only
read the iPad page) were removed in December 2026 once an iPad was bought.
Notes about them below are history.

Settings they use, available to any category: `extra_source_urls`,
`min_price` (filters out accessories), `strict_budget` (nothing over
`max_price`, however discounted or popular), `laptop_specs`, `min_ram_gb`,
`max_gems` and `pinned` (always shown first in the email).

## Public or private repo?

Private is the better default here. Nothing in the code is secret (your
5 SMTP credentials live in encrypted GitHub Secrets either way, never in
the code itself), but `watch_categories.json` reveals things like your
budget and what you're shopping for — not sensitive, but no reason to make
it public either. GitHub Actions works exactly the same on a private repo,
and the free tier gives 2,000 Actions minutes/month — this workflow runs
6 times a day for a minute or two, so it uses roughly 200 to 400 of them.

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

   Optional sixth secret, `SCRAPER_API_KEY` — only needed if you want the
   retailer price-verification fallback described in "Retailer price
   verification" below; skip it for now, nothing else needs it and it's
   easy to add later.

4. **Check `watch_categories.json`** — it ships with a starting set of
   categories (see below); edit thresholds or add your own before or after
   the first run.

5. **Enable Actions** if prompted (Actions tab → "I understand, enable").
   It then emails you every 2 days on its own (GitHub can start it hours late), or you
   can trigger it manually: Actions → Price Check → Run workflow.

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

### The emails

`email_templates.py` builds every email and `notify.py` sends it. The look is
a supermarket reduced sticker: black prices on yellow labels.

From top to bottom, the digest has:

1. **How many new deals there are**, set like a shelf price.
2. **Pinned searches** (any category with `"pinned": true`, currently Dad's
   two). These always appear. With nothing new they stay small, and show an
   earlier match if it's still live, or else the cheapest deal up to 25% over
   budget with a grey price label.
3. **The star deal**: one big photo with its price stuck on. A match for a
   pinned search always gets this spot. Otherwise it's the product with the
   most votes. General sales, lists of different products and holidays never
   get it (`is_one_product()` decides), but still appear further down.
4. **Also hot**: the next two products, from different categories, if there
   are plenty.
5. **Everything else by category**, with a photo, price, shop, voucher code,
   delivery cost, end date, votes and how old the post is.

The title and photo open the shop. If the shop's name isn't underlined, its
link couldn't be found, so they open the hotukdeals post instead. The votes
("1,240° on hotukdeals") always open the post, which has the comments.

`deal_photos.py` turns hotukdeals' mismatched photos into matching tiles, and
draws the sticker on the star deal. The sticker's font, Barlow Condensed, is in
`fonts/` with its licence.

Things to keep if you change the design, because each one has gone wrong or
easily could:

- **Stay under about 102KB of HTML.** Gmail hides the rest. The previous
  design reached 133KB, so its last categories never showed. `_fit()` trims
  each category evenly if needed, and the header then says "best 48 shown".
- **Load nothing from the internet.** An earlier design loaded a web font and
  went to spam. Photos are attached to the email instead of linked.
- **Use tables and inline styles.** Many mail apps ignore anything newer. Dark
  mode is the exception: it's in a `<style>` block and is optional.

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

### Kinds of email, so silence never has to be interpreted

Every 2 days you get at least one of the first three:

1. **The digest**, when there's at least one new deal. The subject names the
   best one, and a match for a pinned search always comes first.
2. **`Deal finder: nothing new this time`**, when nothing new qualified. It
   still shows the pinned searches and says how many deals were checked, so a
   quiet run and a broken one never look the same.
3. **`Deal finder problem: ...`**, when something's wrong (see below). It names
   what failed and links to the run's log. It replaces the second email, and
   comes as well as the digest if some categories still worked.

In between, you only hear from it for one reason:

4. **An alert**, such as `Small iPhone for Dad: iPhone SE 5G for £79`, when a
   pinned search has a new match. Those are checked every 4 hours. GitHub can
   start a check hours late, so "straight away" means the same day, not the
   same minute.

### How pinned searches differ

- **Price drops count.** Other categories remember every deal they've looked
  at. A pinned search only remembers what it sent you, so a £420 laptop is
  found if it drops to £399.
- **Posts with several products are read properly.** hotukdeals files "Samsung
  Galaxy Z Fold6 / iPhone SE 5G £79" as a £479 Samsung. If only a later part
  of the title matches the search's `include_keywords`, that part and its own
  price are used. This works for any category with `include_keywords`.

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
(3) and fires the `Deal finder problem` email — with the raw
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

Asked directly whether to build nothing, a plain (non-stealth,
non-proxy) browser test, or the full retailer price cross-check — the
answer was the full version, so that's what "Retailer price
verification" above is. One correction to the reasoning above, made
before building it rather than after: the "not free at real usage"
concern assumed bulk scraping. This feature only ever runs for gems
that *already* qualified — a handful a week, not every listing on a
page — which is low enough volume to plausibly stay inside most
scraping APIs' permanently-free tier. So `SCRAPER_API_KEY` is wired up
as a real, working fallback, just still opt-in: "likely free at this
volume" isn't the same guarantee as "free," and it's still the one
piece of this project with any dependency on a third party's pricing
page not changing.

The stealth half of this is worth being honest about on its own terms,
separate from the cost question: `playwright-stealth` patching
`navigator.webdriver` and friends is a deliberate attempt to make
automated access look human to a site that's trying to tell the
difference — a materially different posture than the plain, honest
`requests` calls this project makes everywhere else, chosen here
because the retailer-blocking problem is real (unlike hotukdeals') and
already-established (the 403s were confirmed by direct testing, not
assumed). Fetching a retailer's *public product page* — the same page
anyone can open in a browser, at a low, human-scale request rate,
triggered only for deals a person would plausibly click through to
anyway — sits closer to "browsing with extra steps" than anything
adversarial. Still a real line crossed from "polite scraping," not a
free pass — if that trade-off looks different in hindsight, exclude
_deal_finder.py_'s retailer-price call by unsetting or removing it; the
core scanner works exactly the same without it.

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
break), folded into the same `Deal finder problem` email
rather than a new one.

On its own, this only changes the link destination — prices are still
parsed from hotukdeals' community-written text (see "A note on
accuracy" below), not verified. "Retailer price verification" below is
what closes that gap, for gems where it can.

### Retailer price verification

Resolving the retailer link is half of a real fix for the accuracy
problem above — the other half, added 2026-08-17, is actually reading
what the retailer is charging *right now* and comparing it to what
hotukdeals' community-submitted "was"/"now" prices claim. This was the
"Expansionist" advisor's idea from the 2026-08-15 council session
(`council-report-2026-08-15.html`), picked back up once the reliability
groundwork from that session had actually shipped.

**Why a real browser, not `requests`.** Direct `requests` calls to
Currys, Argos, and AO.com return `403 Forbidden` (confirmed by testing
all three directly — see "Retailer links" above); John Lewis times out.
A real headless browser (Playwright) has a genuinely different network
fingerprint — real TLS/HTTP2 handshake, real JS execution, no
`python-requests` User-Agent — which clears some of that without any
deception beyond "using an actual browser." `playwright-stealth` goes
further, patching known automation tells (`navigator.webdriver`, etc.)
for sites checking more than the naive stuff. Both free, no proxy
involved — see "2026-08-17: workaround discussion" below for why this
stops short of a paid proxy/scraping service by default.

**How the price gets read once the page loads**, in reliability order:
1. **schema.org JSON-LD** (`<script type="application/ld+json">`,
   `Product`/`Offer`). The most reliable signal specifically because
   it's retailer-agnostic — most UK e-commerce sites embed this for
   Google Shopping/rich snippets regardless of their page's actual
   layout, so it doesn't need per-retailer tuning.
2. **Open Graph** product-price meta tags — a second, also
   retailer-agnostic fallback.
3. **A generic "£ near a price-ish class/id" regex** — the least
   reliable of the three, genuinely retailer-specific, used only when
   neither structured-data signal is present.

All three (`extract_price_from_json_ld`/`_opengraph`/
`_markup_heuristic` in `retailer_price.py`) are covered by
`test_retailer_price.py` against hand-crafted fixtures modelling real
schema.org/Open Graph shapes — but, same caveat as `TEMPERATURE_RE`:
this project's dev environment can't reach Currys/Argos/AO.com/etc. to
check any of this against an actual retailer page. The fixtures
validate the extraction *logic*; whether real pages actually match one
of these three shapes is confirmed by the run log, not assumed. Watch
for `retailer's live price (...)` vs `couldn't verify retailer's live
price` lines after this ships.

Worth separating what actually got verified before shipping from what
didn't, rather than lumping it all under one caveat: the *mechanics* —
launching a stealth-patched headless Chromium, rendering content, and
running the three extractors against it — were verified locally against
synthetic rendered HTML (this dev environment has its own pre-installed
Chromium for tooling purposes, unrelated to hotukdeals/retailer access,
which was enough to confirm the pipeline wires together and runs
without crashing). What specifically *wasn't* checked is whether real
Currys/Argos/AO.com/John Lewis pages actually carry JSON-LD, Open
Graph, or matching class names in practice, and whether Playwright
alone gets past their blocking at all — that part is genuinely unknown
until the first live gem with a resolved retailer link comes through.

**What you actually see**: for a gem where the check succeeded, the email
gets an extra line. "Price confirmed on the shop's page" means within 3%.
"Now £79 on the shop's page" gives the shop's price when it differs, in red
if it's higher. "£184 before the code" means the deal needs a voucher code,
so a higher price on the shop's page is expected. No line at all means the
check couldn't get a price. That's never treated as a mismatch.

**Failure isolation**: this only ever runs for gems that already
qualified via the existing price/discount/temperature rules — not bulk
scraping every listing — and every failure mode (missing Playwright
install, browser crash, navigation timeout, nothing extractable) is
caught broadly and degrades to no note, never blocks a gem from being
flagged or emailed. The CI step that installs Chromium
(`Install Playwright Chromium` in the workflow) runs with
`continue-on-error: true` for the same reason: this is a bonus signal
layered on top of the core scanner, not a dependency of it.

**Optional `SCRAPER_API_KEY` fallback**: if a retailer's blocking is
actually IP-range-based rather than fingerprint-based, no browser
fingerprint fixes that from the same IP — Playwright alone won't get
past it regardless of how well it's disguised. `retailer_price.py`
falls back to [ScraperAPI](https://www.scraperapi.com/) (their
`render=true` mode, which runs the page through their own headless
browser + proxy pool) only if `SCRAPER_API_KEY` is set as a repo
secret; unset, it's a silent no-op, not an error — the feature works
without it, just with lower coverage on the hardest sites. Deliberately
*not* wired up by default: this is the one piece of this project with
a real (if likely small — see below) recurring cost, so it's opt-in
rather than assumed.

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

### 2026-08-17: broadening for volume — 8 new categories

Requested explicitly: "I genuinely want like at least 50 new deals."
The 5 original categories are all deliberately narrow, personally-
curated ("Laptop for Dad" specifically, iPad specifically) — that
design was right for its purpose, but it structurally caps how much
volume is possible, independent of anything else tuned this session.
Added 8 broad, generic categories on the same already-proven hotukdeals
pipeline (no new scraping risk — same fetch/parse/evaluate code path
verified across 30+ live runs, just pointed at more tag pages):
**Gaming**, **TVs**, **Headphones & Speakers**, **Toys & Games**,
**Home & Garden**, **Mobile Phones**, **Health & Beauty**, **Clothing
& Footwear** — 13 categories total now, each with its own
price/discount thresholds set to a reasonable-but-loose first pass
(e.g. 25-40% discount, price ceilings scaled to what "cheap" means for
that product type), same accessory-exclusion pattern as
Laptop/iPad/Kitchenware where an obvious false-positive risk existed
(phone cases for Mobile Phones, wall mounts for TVs, etc.).

**Honest caveat, and what actually happened**: the `/tag/<category>`
slugs for the new categories were best-effort guesses, not confirmed
against the live site — and the self-diagnosing safety net worked
exactly as described: the very first live run's `check_scanner_health()`
caught 3 wrong ones (`Toys & Games`, `Home & Garden`, `Mobile Phones`
all returned 0 listings) via a real `Deal finder health check failed`
email, not silent failure. Fixed by switching those 3 specifically to
`/search?q=<term>` instead of a guessed tag slug — more reliable
because it doesn't depend on knowing hotukdeals' exact tag taxonomy,
same mechanism already documented in "Using it for other items" above.
The other 5 new slugs (`gaming`, `tv`, `headphones`, `health-beauty`,
`clothing`) were right on the first try.

**Result, from that same first live run**: 38 hidden gems found in one
run, across categories that had been averaging roughly 1 gem across
several days before this change. Direct, measured validation that the
volume bottleneck really was category breadth and threshold tightness,
not something else — see "2026-08-17: retailer price checks vs. volume"
below for what that same run also broke.

Category count roughly triples (5 → 13); the run-frequency multiplier
this paragraph originally described (2x/day → 6x/day) was reverted the
same evening — see "2026-08-17: back to 6am/6pm" below — so the actual
net change is 5×2=10 → 13×2=26 category-scans/day, still comfortably
free-tier either way (see "Public or private repo?" above).

### 2026-08-17: retailer price checks vs. volume — a real bug and a real cap

The 38-gem run above also surfaced two problems that only show up at
actual volume, not in testing at the scale this was built and verified
against.

**A real correctness bug**: one gem's retailer-price note read
`retailer's live price (playwright): £0.00` — Harvey Norman, resolved
to `harveynorman.co.uk/?variant=...`, a broken/generic URL (a stray
query param on the homepage, not a real product page). The markup
heuristic (see "Retailer price verification" above) still matched
*something* price-classed but unrelated on that page and reported it
as a real £0 price — which `compare_to_retailer_price()` would have
happily reported as "even lower!", actively misleading rather than
just unhelpful. Fixed at the root: `_to_float()` in `retailer_price.py`
now rejects non-positive results everywhere (no real product costs £0
or less), so every extraction strategy is protected by one change
rather than needing the same check repeated three times. Covered by
`ToFloatSanityTests` in `test_retailer_price.py`, including the exact
scenario (JSON-LD reporting £0, falling through to a valid Open Graph
price instead of stopping at the bad one).

**A real performance problem**: that same run took 4+ minutes, almost
entirely on sequential per-gem Playwright browser launches (retailer
price verification was built and tested at "a few gems a week" —
volume was explicitly not the goal yet when it shipped). Added
`MAX_RETAILER_PRICE_CHECKS_PER_RUN` (20) in `deal_finder.py`: a budget
shared across the whole run (not per-category), decremented once per
actual price check attempted. Gems beyond the budget still get found,
flagged, and emailed with their price/discount/temperature reasons
intact — they just skip the extra retailer-price note, the same
degraded-but-working behavior as when Playwright itself is unavailable.
Covered by `RetailerPriceBudgetTests` in `test_deal_finder.py`: gems
beyond budget still flagged, zero budget skips every check, and the
budget is confirmed shared across separate `process_category()` calls
(as `main()` actually does it) rather than reset per category.

One thing this doesn't fully solve: 20 browser launches at ~5-20s each
is still up to several minutes on a big run — bounded now instead of
unbounded, not fast. If run duration matters more than retailer-price
coverage as volume keeps climbing, lowering the constant is a one-line
change; reusing a single browser instance across gems instead of one
per gem would cut overhead further but wasn't done here to keep each
gem's check fully isolated (one page's failure can't affect another's).

### 2026-08-17: back to 6am/6pm, and filtering out rubbish

Two follow-ups, both requested directly after seeing the 38/58-gem runs
above in practice.

**Schedule reverted to 6am/6pm only.** Every-4-hours was meant to catch
more deals before they expired, but in practice most of the extra
firings just reconfirmed "nothing new" — the category/threshold work
above already broadened what counts as a gem, so the volume problem
was never really about how *often* the scan ran. Reverted the cron
schedule and the "Check UK local time" step's target hours back to the
original two; see "Too many/few alerts" in Troubleshooting for the
mechanics.

**Quality filtering** — the explicit ask: "make sure the bot is
actually filtering through random rubbish and genuinely good deals."
Looking at the actual 58-gem run's output (not assumed problems)
turned up four real, distinct failure modes, all fixed:

1. **Cross-listing price contamination.** "Apple AirPods Pro 3 Wireless
   Earbuds" (no price anywhere in its own title) got flagged at a
   nonsensical £3.00 — `nearby_text()`'s ancestor climb had picked up a
   *different*, cheaper listing's price from a shared container. Fixed
   two ways: the anchor's own text is now checked first (skips the
   climb entirely when the price is genuinely in the title), and a
   container is only trusted — for its price or as the length-based
   fallback — if it doesn't also hold a link to a *different* deal
   (comparing hrefs, not just counting links, so a title link plus a
   thumbnail link to the *same* deal doesn't wrongly trigger this).
   Re-running the exact AirPods scenario post-fix correctly surfaces
   nothing for the AirPods listing itself (no real price to report) and
   still correctly flags the genuinely cheap neighbouring cable at £3 —
   the contamination was hiding a real gem under the wrong title, not
   inventing one from nothing.
2. **Scam/counterfeit-risk marketplaces.** "Nintendo Switch 2 Gaming
   Console... @ UK Tech Authorized Store" at £20 via AliExpress — a
   brand-new, hard-to-get console at a throwaway price from a
   marketplace with essentially no seller vetting is the textbook shape
   of a non-delivery or counterfeit listing, not a hidden gem, and only
   gets easier to hit once loosened thresholds let more "cheap" things
   through. `is_low_trust_retailer()` drops any gem whose resolved
   retailer name or URL matches AliExpress, Wish, Temu, DHgate, or
   Alibaba — checked against the *resolved* retailer, not the
   hotukdeals title, since that's the one thing here that's actually
   confirmed rather than community-typed. These marketplaces do carry
   some legitimate listings too; dropped anyway, matching the existing
   "err toward under-alerting rather than spamming/misleading"
   philosophy rather than trying to tell good listings from bad ones on
   these specific sites.
3. **"(Used)" items slipping through.** "(Used) Xbox One Consoles
   500GB..." cleared Gaming's price bar despite explicitly saying it's
   second-hand — nothing excluded "used" the way refurb/preowned/
   renewed already were. Added `"(used)"` (parenthetical, deliberately
   — bare `"used"` would also match inside `"unused"`, which means
   brand new, and `"focused"`) to every category's `exclude_keywords`.
4. **Broken retailer links presented as valid.** A Google Pixel gem's
   retailer link resolved to `uswitch.com/404` — the redirect itself
   didn't raise an exception, it just landed on a dead page, and
   `resolve_retailer_link()` never checked the final response's status
   before treating it as a good link. A broken destination is worse
   than no destination (it's a link the reader will actually click), so
   it's now rejected the same way a failed redirect already was,
   falling back to the hotukdeals thread instead. The gem itself still
   gets flagged if its price is genuine — only the broken link is
   dropped.

11 new tests cover all four (`test_prefers_own_text_over_a_sibling_listings_price`,
`LowTrustRetailerTests`, `ResolveRetailerLinkStatusTests`,
`test_used_condition_marker_excluded_regression` +
`test_used_exclusion_does_not_false_positive_on_unrelated_words`), plus
a combined integration check replaying all four real scenarios on one
synthetic page together and confirming each is filtered correctly
without dropping the genuine deals sitting right next to them.

### Adding a new source (beyond hotukdeals)

2026-08-17: requested explicitly — "are there no similar websites we
can also use" — to increase the odds of catching deals, since a single
site only has so much inventory. Real UK candidates: **LatestDeals.co.uk**
(closest actual analog — same community-voted-deal model as hotukdeals),
**MoneySavingExpert's Deals forum** (active, but an old-style forum
layout with prices in free-text posts, messier to parse reliably than
a deal-card site), and **VoucherCodes.co.uk** (weaker fit — mostly
discount codes, not the kind of product deals this tool is built
around, included anyway per "as many as possible").

**Why this can't be built the way everything else in this project
was**: every fix that turned out wrong earlier (`TEMPERATURE_RE`, the
Laptop keyword bug) was still built on a working, already-verified
fetch pipeline — testable locally, or fixable from a live run's log
within the same session. A brand-new site is different: zero visibility
into its URL structure or markup exists until code actually runs
against it, and this project's dev environment can't reach any of
these three candidates to check first (confirmed — same strict egress
allowlist that blocks hotukdeals.com directly blocks
latestdeals.co.uk, forums.moneysavingexpert.com, and
vouchercodes.co.uk too; not a hotukdeals-specific rule). Guessing full
scraping logic for three unknown sites at once would be the same
mistake that shipped `TEMPERATURE_RE` broken, three times over.

**So this is being done in two phases, evidence first:**

1. **Probe** (`probe_source.py`) — fetches a URL and reports what's
   actually there: counts of candidate deal-link patterns
   (`/deals/`, `/deal/`, `/showthread.php`, etc. — a starting guess
   list, not assumed correct), sample real hrefs/text for whichever
   pattern has the most hits, and a fallback "most common first path
   segment on the page" signal that works even when every guessed
   pattern misses entirely. Changes nothing, sends no email, doesn't
   touch `watch_categories.json` or `deal_state.json` — purely
   diagnostic, run via the workflow's `probe_new_sources` checkbox
   (Actions tab → Run workflow) or directly with
   `python probe_source.py <url> [<url> ...]`. `test_probe_source.py`
   covers its one piece of real logic (resolving relative vs. absolute
   vs. off-site hrefs to a path segment) against synthetic HTML — the
   probe itself has nothing further to unit-test, since its entire job
   is reporting on markup nobody's seen yet.
2. **Real scraping logic** — written per-source once the probe's output
   shows what's actually on the page, the same "fix from evidence, not
   a second guess" discipline that fixed `TEMPERATURE_RE`'s and the
   Laptop category's real bugs. Not written yet as of this section —
   check the probe's first live run output (Actions run history, or
   ask an AI assistant to read it) for what's actually there before
   assuming any of the above candidate patterns turned out to be right.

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
- **Too many/few deals**: each category sends its best 6 per email
  (`max_gems` in `watch_categories.json` changes that).
- **Too many/few emails**: change `EMAIL_EVERY_DAYS` in `email_templates.py`
  (whole days, 1 or more). The morning run sends the full email when it's due.
  The other runs only check pinned searches and usually send nothing, so a
  quick green run with no email is normal. Its notice says what it found.
  Remove `"pinned": true` from a category to stop its alerts. Runs you start
  by hand always send the full email.
- **Every run fails in seconds with no log**: open the run and read the
  annotation. "Recent account payments have failed or your spending limit
  needs to be increased" is a GitHub billing block, fixed under GitHub →
  Settings → Billing & plans. No code change can get past it.
- **No email arriving**: check the Actions run's **summary page** first — a
  missing secret or failed SMTP send shows up there as a yellow/red
  annotation (`notify.py` names exactly which secret is missing, or the
  underlying connection/login error), not just buried in the step log.
  Both connection failures (bad host, DNS, timeout) and SMTP-level failures
  (bad login, rejected send) are caught — neither crashes the run, so other
  categories still get checked either way. Double check you used
  an **app password**, not your normal account password — most providers
  reject plain passwords for SMTP.
- **Gems never show a retailer price note**: check the run log for
  `couldn't verify retailer's live price` vs no mention at all (the check
  only runs for gems with a resolved retailer link in the first place —
  see "Retailer links"). If the `Install Playwright Chromium` step failed
  (it's allowed to, via `continue-on-error`, specifically so this never
  blocks the core scan — see "Retailer price verification"), that alone
  explains it; check that step's own log for why the install failed. If
  the install succeeded but pages still can't be read, that retailer is
  probably blocking on more than Playwright + stealth can clear — the
  optional `SCRAPER_API_KEY` fallback is the next thing to try.
