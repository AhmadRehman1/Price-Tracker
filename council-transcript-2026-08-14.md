# LLM Council Transcript — Deal Tracker Improvements

**Date:** 2026-08-14
**Subject:** What should be improved or added next to the price-tracker deal-alert project?

---

## Original request

"think of improvements and then act upon" (via `/anthropic-skills:llm-council`)

## Framed question

A personal, free, hobby deal-tracking tool for a UK-based individual user. It runs on GitHub Actions (twice daily, 6am/6pm UTC), fully automated with zero ongoing manual intervention, and emails the user an HTML digest when it finds "hidden gem" deals.

**Current architecture:**
- `deal_finder.py` scans hotukdeals.com tag pages (currently just `/tag/laptop` and `/tag/ipad`) for deal listings, extracts prices via regex on community-posted text, and flags deals that are either cheap outright or steeply discounted vs. an original price.
- `check_prices.py` watches specific individual product URLs the user names directly (currently unused — `products.json` is empty `[]`).
- Four categories currently configured: "Laptop for Dad" (16GB RAM required laptops under £450, 25%+ off), "iPad (base)" (entry-level iPad under £380, 12%+ off, explicitly excludes iPad Air/Pro/Mini), "iPad Air" (under £520, 15%+ off, iPad Pro explicitly excluded), "Promotions" (gift-card/trade-in/student-discount style Apple promotional offers, separated out because they're a different kind of deal than a discounted product).
- Deals are deduplicated via a `deal_state.json` file that's committed back to the repo automatically after each run.
- Real retailer links are resolved for each flagged deal (hotukdeals cloaks its actual outbound link behind JavaScript, but the underlying redirect URL is embedded as JSON in the page and can be followed with a plain HTTP request — no browser automation needed). Falls back to the hotukdeals link if resolution fails.
- One digest email per run (not one per deal), HTML with a plain-text fallback, sent via Gmail SMTP through GitHub Actions secrets.

**What's already been tried and explicitly rejected:**
- Scraping retailer sites (Currys, Argos, AO.com, John Lewis) directly instead of/alongside hotukdeals — all either 403 plain requests or time out; a real headless browser would likely still get blocked from GitHub's datacenter IPs, and the user decided it's not worth pursuing given the dead-link risk.
- An earlier redesign of the digest email using an external Google Fonts link got the email flagged as spam by Gmail — removed, now uses system fonts only, zero external resources.

**Constraints:** Zero budget, must remain fully unattended, user is not a developer (changes happen via natural-language requests to an AI assistant), personal single-user use.

**The question:** What should be improved or added next?

---

## Round 1 — Advisor responses

### The Contrarian

The fatal flaw isn't coverage — it's that this system can die silently and nobody will ever know. You've built something explicitly "fully unattended," which means the failure mode isn't "it breaks," it's "it breaks and keeps reporting success." If hotukdeals tweaks its page markup tomorrow, your regex extraction returns zero matches, the digest either stops sending or sends an empty "no gems today" email, and the user reads that as "quiet week," not "tool is dead." You have zero instrumentation distinguishing "no deals found" from "scraper is broken." That's not a hypothetical — you're regex-parsing community-posted text on a single third-party site with no fallback source, and you've already had one adjacent failure (the Google Fonts spam-flag incident) that you only caught because you happened to notice. Add a heartbeat: if zero deals are found N runs in a row, or the scrape returns a suspiciously small page/zero listings entirely, send a distinct "I think I'm broken" email. That costs nothing and is the single highest-leverage addition here.

Second: you have dead code in production. `check_prices.py` with an empty `products.json` is a whole unused subsystem sitting in the repo, waiting to bit-rot or be a source of confusion the next time you ask an AI assistant to "add a feature" and it gets confused about which watcher owns what. Delete it or commit to using it — don't let it linger as ambiguous surface area.

Third: the `deal_state.json` auto-commit-back is a single point of failure you haven't stress-tested — a token expiry or permissions change silently breaks dedup and either resurrects every old deal at once or halts commits entirely, and again, nothing tells you.

### The First Principles Thinker

Before improving this tool, ask what "hidden gem" actually means, because right now it's defined wrong. A deal is flagged as a percentage off some "original price" — but on hotukdeals that original price is community-typed text: often a manufacturer RRP nobody has charged in two years, or a retailer's own inflated "was" price used to manufacture the appearance of a discount. The tool isn't measuring value, it's measuring someone else's marketing copy. It's been running long enough that deal_state.json is accumulating real history — that history should be repurposed to track actual observed prices per product over time and flag deals against what things have genuinely sold for. That's the only definition of "hidden gem" a rational buyer should trust, and it's a data problem, not a scraping problem, so it sidesteps the retailer-blocking wall already ruled out.

Second: interrogate the categories, not just the code. "Laptop for Dad" reads like a gift for a specific past occasion. If that laptop's already been bought, this category is dead config, quietly consuming Actions minutes and inbox attention twice daily, forever — because nothing in a zero-touch pipeline ever asks "is this still needed?" That's the systemic risk of full automation with no feedback loop: configuration drifts away from actual need and nothing breaks to signal it. Before adding sources or categories, confirm the four that exist are still live wants, not artifacts of whenever this was set up.

Third: don't reach for "scrape more retailers" as the coverage fix — that's already been tried and correctly rejected. The real gap isn't retailer coverage, it's other aggregator sites doing the same crowd-curation job hotukdeals does — Idealo, LatestDeals, r/ukdeals — sources that hand you the same anti-bot-free access without duplicating hotukdeals' blind spots.

### The Expansionist

The most undervalued asset in this system isn't the laptop or iPad logic — it's the pipeline itself: scrape, resolve real links, dedupe, digest, email, zero-touch. That pipeline is category-agnostic. Right now it's pointed at exactly two hotukdeals tags. That's leaving almost all the upside on the table for the cost of editing a JSON config, which the user can already do via natural language. Every additional category — kitchen appliances, TVs, tools, gaming gear, whatever this household actually buys — is nearly free marginal coverage once the scraping and email infrastructure already exists. I'd push hard to scan far more broadly: more tags, or even hotukdeals' front-page "hot" feed, filtered down by the same category rules. More surface area means more chances to catch a genuine hidden gem the user never thought to ask about.

Second, bigger idea: `deal_state.json` is quietly becoming a price history database, and nobody's using it as one. Right now "steeply discounted" is judged against a retailer's stated original price — which is often inflated marketing fiction. But six months of twice-daily scrapes gives you ground truth: "this is the lowest price this specific laptop has hit in 4 months." That's a categorically stronger signal than percent-off-RRP, and it's sitting there unused, accumulating for free every run. Turning that history into the primary trigger — not a nice-to-have — would take this from "discount alert bot" to something closer to real deal intelligence, and it costs nothing extra to build since the data collection is already happening.

### The Outsider

The system fonts get you into Gmail's inbox. Nothing else here does. Look at what's actually enforcing quality control on this pipeline: the whole thing runs on regexes parsing sentences that random strangers on hotukdeals typed into a comment box. "extracts prices via regex on community-posted text" — that phrase alone should be flashing red. Community deal posts are notoriously inconsistent: "£450 (was £600, or £520 at Argos)", typos, prices mentioned for accessories or bundles, sarcastic comments, multiple prices in one thread for different colors/storage tiers. A regex has no idea which number is the actual price. I'd bet money the current "hidden gem" flags include a non-trivial number of false positives already, and the user just hasn't been burned badly enough yet to notice — or has quietly stopped trusting the emails.

Nobody in this brief mentions accuracy validation. There's no confidence score, no sanity bound ("if extracted price is £12 or £8,000, discard"), no cross-check against the *previous* seen price for the same product to catch regex misfires. That's the single highest-leverage fix and it's invisible in this writeup, which itself is a tell — it wasn't front of mind for whoever wrote this brief either.

Second, more of a gap than a risk: the user is UK-based and the tool only watches hotukdeals tag pages for two categories (laptop, ipad) plus a completely unused `check_prices.py`/`products.json`. Why does that file exist and sit empty? If specific-URL watching was worth building, why is it dormant? Either finish wiring it up for things the user actually wants tracked, or admit it's dead code and say so — an unused sibling script to the one that's live is exactly the kind of thing that quietly rots and confuses future "fix this" requests to an AI assistant that has to guess which file matters.

### The Executor

The single highest-priority fix here is silent failure detection, and it's a two-hour job, not a redesign. Right now if hotukdeals changes their page markup and the regex stops matching, the script doesn't crash — it just finds zero deals and sends nothing. The user has no way to distinguish "no deals today" from "the scraper is broken." Add one check: if a tag page scan returns fewer than some floor (say 5 listings, when it normally returns 30+), fire a separate "scraper may be broken" email distinct from the digest. That's the whole fix. Do this first, before anything else on this list, because every other improvement is worthless if the tool can silently die for three months and nobody notices.

Second, concrete and cheap: check_prices.py is dead weight. Either the user names 3-5 specific products they actually want tracked and you populate products.json this week, or you delete the file. An empty, unused watcher sitting in the repo is just something that'll confuse the next AI assistant asked to modify this thing six months from now.

Third: adding more tag pages (/tag/monitors, /tag/gaming-laptops, whatever) is a five-minute copy-paste of the existing pattern — do it now while you're in the file, don't treat it as a future project.

Fourth, verify right now, today: does a Python exception in deal_finder.py actually fail the GitHub Actions run (so the user gets a "workflow failed" notification), or is it caught somewhere and swallowed? Go look. If it's swallowed, that's a second silent-failure path stacked on top of the first one, and it's the same afternoon's work to fix both.

---

## Round 2 — Peer review

*Anonymization key: A = Expansionist, B = Outsider, C = Contrarian, D = Executor, E = First Principles Thinker*

### Reviewer 1 (as the Contrarian)
**1. Strongest: D.** Most concrete and sequenced — silent-failure detection with an actual threshold (5 vs 30+ listings), a scoped ultimatum on `check_prices.py`, a "do it now" on extra tags, and a distinct, verifiable action item: go check whether an exception in `deal_finder.py` actually fails the GitHub Actions run or gets swallowed. It reads like a punch list you could execute today, not just a diagnosis.

**2. Biggest blind spot: A.** It's the only response that never mentions reliability, silent failure, or the dead `check_prices.py` — the two issues B, C, and D independently converged on. A optimizes for coverage expansion on a pipeline whose trustworthiness was never established; more categories just means more surface area for the exact regex/accuracy problems B raises.

**3. What all five missed:** the user is explicitly "not a developer," yet C and D's alerting proposals give no fix path once that alert fires. An error email is useless to someone who can't debug it. None propose the obvious answer given this user's actual workflow — paste the failure into an AI coding assistant and say "fix it." Also unaddressed: the redirect-follow link-resolution step is a second, independent silent-failure surface (wrong/dead retailer links) distinct from the regex-parsing one everyone focused on.

### Reviewer 2 (as the First Principles Thinker)
**1. Strongest: D.** Same silent-failure catch as C, but goes further: a concrete threshold instead of a vague "heartbeat," and a "verify today" step — check whether an unhandled exception actually fails the GitHub Actions run or is swallowed. Explicitly orders its points by leverage/cost, which matters more for a non-developer than an unordered list.

**2. Biggest blind spot: E.** Builds its second and third points on facts allegedly "not in the brief" — *(Chairman's note: this critique was factually mistaken; both "Laptop for Dad" and the rejected-retailer-scraping attempt were explicitly stated in the original brief. Discounted in synthesis.)*

**3. All five missed:** whether hotukdeals will keep tolerating a twice-daily scrape from recognizable GitHub Actions IP ranges — an outright block is a distinct single point of failure from a markup change. None give the non-developer user a way to correct false positives/negatives over time.

### Reviewer 3 (as the Expansionist)
**1. Strongest: D.** Same top-priority insight as C but goes further with explicit priority ordering, cheap wins bundled in, and a concrete verification step turning speculation into an action a non-developer can execute today.

**2. Biggest blind spot: A.** Both points are purely additive/growth-oriented. Never addresses reliability — no mention of silent failure, regex accuracy, or the dead `check_prices.py` — despite the prompt stressing "fully unattended" twice and a non-developer owner.

**3. What all five missed:** no lightweight regression-test fixture (saved sample HTML/post text) to catch scraper breakage *before* deploy. No mention of credential/secret lifecycle for the email-sending step itself (SMTP/app-password expiry).

### Reviewer 4 (as the Outsider)
**1. Strongest: D.** Most actionable — explicit priority ordering with justification, cheap wins bundled in, and a concrete verification step turning speculation into an executable action.

**2. Biggest blind spot: A.** Pushes to scale scraping surface while never addressing that extraction is unvalidated regex-on-strangers'-text or that failures are invisible — multiplies both false positives and silent-break vectors.

**3. All five missed:** no regression-test fixture; `deal_state.json` growing forever via twice-daily commits with no retention/pruning strategy; GitHub Actions' shared runner IPs getting rate-limited/blocked by hotukdeals' anti-bot measures — a distinct failure mode from markup changes.

### Reviewer 5 (as the Executor)
**1. Strongest: D.** Only response that's immediately actionable and correctly prioritized — leads with silent-failure detection using a concrete threshold, closes with a testable verification step.

**2. Biggest blind spot: A.** Never mentions reliability, silent failure, or extraction accuracy at all — its lead recommendation directly multiplies the fragile regex-parsing surface that B, C, and D all flag as the system's core weakness.

**3. All five missed:** anti-bot/IP-blocking risk. GitHub Actions runner IPs are well-known datacenter ranges that sites like hotukdeals commonly rate-limit or block — a silent-failure root cause distinct from "markup changed" that every heartbeat proposal implicitly assumes away.

---

## Chairman's synthesis

### Where the Council Agrees

**Reliability is the crisis, not coverage.** C, D, and B independently converged on the same underlying diagnosis from three different angles: C and D both identified that a "fully unattended" tool with zero instrumentation can die silently and report success forever. B arrived at a companion version from the accuracy side: the tool can also be *silently wrong* — regex misfires on inconsistent community text could already be generating false positives, and nothing checks for that either. These aren't competing concerns, they're two faces of the same gap: the system has no way of knowing whether it's telling the truth.

**Dead code needs a decision, not a shrug.** B, C, and D all flagged `check_prices.py` / empty `products.json` as a liability — not because unused code is inherently bad, but specifically because this user's change process is "ask an AI assistant in natural language," and an unused sibling script is exactly the kind of thing that causes a future assistant to guess wrong about which file matters. All three want the same resolution: wire it up with 3-5 real products this week, or delete it.

**D was independently rated strongest by all five reviewers.** Every reviewer cited the same reason: it's the only response with a concrete, testable threshold *and* a verification step nobody else proposed — checking whether a Python exception fails the GitHub Actions run or gets silently swallowed.

**A was independently flagged as the blind spot by all five reviewers.** The expansion argument is structurally sound, but every reviewer noted it never engages with reliability at all. Worse, more tag pages means more regex-parsing surface on the exact mechanism B and C identified as unvalidated — expansion right now doesn't just ignore the risk, it multiplies it.

### Where the Council Clashes

**Expand now vs. stabilize first.** A wants to scan more tags/categories because the infrastructure is already built and marginal cost is near zero. C, D, and B want reliability work first. Given the brief's explicit "zero ongoing manual intervention" constraint, the reviewers' unanimous siding with C/D/B on sequencing is the right call.

**Two different visions for "what deal_state.json becomes."** A and E both spotted that `deal_state.json` is quietly turning into a price-history database, but want to spend that asset differently. E wants to use it to *redefine* what "hidden gem" means (a data-integrity fix). A wants to use the same infrastructure to *broaden* what gets scanned. These compete for the same next slice of effort.

**Binary failure detection vs. graduated accuracy checking.** C/D's heartbeat is a trip-wire. B's concern is subtler: the scraper can be running fine, finding plenty of "deals," and still be wrong on individual extractions. No advisor explicitly reconciled these as complementary layers, but they should both exist.

### Blind Spots the Council Caught

- **GitHub Actions runner IPs are a known, blockable range.** Three reviewers (2, 4, 5) independently flagged this — a *distinct* failure mode from "the page markup changed." A robust heartbeat needs to distinguish "got a page back but found nothing" from "couldn't fetch the page at all."
- **No regression-test fixture.** Reviewers 3 and 4 both noted nobody proposed saving known-good sample HTML to test extraction logic before deploying a change.
- **An "I think I'm broken" email needs a fix path, not just an alarm.** The user isn't a developer — the alert should carry enough diagnostic detail that the user's next move (paste it to an AI assistant) actually works.
- **The redirect-follow link-resolution step is its own silent-failure surface**, separate from regex-parsing (Reviewer 1).
- **No feedback loop for the user to mark a "gem" as bad** (Reviewer 2).
- **SMTP/app-password expiry** (Reviewer 3) and **unbounded growth of `deal_state.json`** (Reviewer 4).

**Correction for the record:** Reviewer 2 flagged E for allegedly inventing facts not in the brief. Both facts ("Laptop for Dad", the rejected retailer-scraping attempt) were explicitly stated in the original brief — that specific critique is wrong and was discounted. It doesn't affect E's actual proposal or Reviewer 2's other findings.

### The Recommendation

Fix reliability before adding anything. In order:
1. Silent-failure detection (extended per peer review to distinguish "fetch failed / likely IP-blocked" from "fetched fine but found nothing" from "markup looks different than expected"), verified against whether GitHub Actions actually surfaces a script exception as a failed run.
2. Resolve the dead code — populate `products.json` with real products this week, or delete `check_prices.py` entirely.
3. Only then, layer in E's redefinition of "hidden gem" using `deal_state.json`'s accumulating price history instead of trusting community-typed "was" prices.

Hold A's "scan more tag pages" idea until after step 1 ships — every additional page scanned today is more surface for a failure the tool still can't detect.

### The One Thing to Do First

Add failure-detection to `deal_finder.py` in one sitting: track listings-found per run, and if a run comes back suspiciously low or empty, send a separate "this tool may be broken" email — distinct from the regular digest — that includes the raw diagnostic (what was fetched, HTTP status, listing count) so the user can paste it straight to an AI assistant and get it fixed. As part of that same sitting, verify directly whether an uncaught exception in the script currently fails the GitHub Actions run or gets swallowed — if it's swallowed, that's the same bug wearing a different hat.

---

*Council convened via `/anthropic-skills:llm-council`. Full HTML report: `council-report-2026-08-14.html`*
