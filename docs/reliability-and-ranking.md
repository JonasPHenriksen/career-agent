# Reliability and ranking

Written 2026-11-28, after the first check of the app's data against the real job ads. Personal numbers and the
reasons behind them are in `data/notes/` (not in git; part of the personal backup).

## Three zones

The app has three zones, and they fail in different ways.

1. **The edge: getting the ad from the internet.** Job boards hide the place outside the ad text, give teasers
   instead of ads, keep dead ads around, build pages in the browser, and change without warning. This never
   settles. It is kept under control, not finished: every page the app reads or judges is opened in a real browser
   (`browser.py`, browser-first since 2026-11-30), rules for the common cases, the model when the rules can't tell,
   checks that flag what still goes wrong (`health.py`), and a source review every four weeks (a to-do on Today).
   The plain fetch still goes first for what only it can tell (a page that doesn't exist, a PDF, a site that refuses
   the app); feeds, APIs and robots.txt are data and stay plain. A site that refused the app is never opened in the
   browser to get around it.
2. **Interpretation: turning an ad into a record.** Title, employer, place, work mode, deadline, and the judgments
   on top (screening, repeats, fit). The model handles the variety well but is probabilistic: right almost always,
   now and then a bit off. The weekly ad-reading check and the weekly proof measure how often.
3. **The core: everything after the record is in the database.** Ranking, filtering, deadlines, the job list,
   tracking, the drafting workflow. Ordinary, predictable code, guarded by the tests. Bugs here are rare and stay
   fixed.

Almost every hole found on 2026-11-28 lived in zone 1 or at its border with zone 2.

## Why it will never be perfect, and why that's fine

The web keeps changing and some of it is closed to robots, so some ads will always be missed, misread or found dead
too late. Searching by hand had the same problems; nothing kept count. What the app adds is breadth (dozens of
sources), consistency (the same rules every day), and saying when it is unsure instead of quietly getting it wrong.

What watches for problems:

| Check | Where | How often |
|---|---|---|
| Rule checks on jobs (no place, teasers, fits that weigh the place…) | Data checks | every time you look |
| Rule checks on sources (fails, no listings, gone quiet, empty fields) | Data checks → Job sources | every time you look |
| Ad-reading check: 20 ads compared with what was stored | Data checks | weekly, first weeks |
| Proof: 10 screened-out listings read in full, 5 hidden repeats re-compared | Data checks → Screening and repeats | weekly, always |
| Ad still up | before writing; top jobs every 6 hours | continuous |
| Source review with Claude Code | to-do on Today | every 4 weeks |

The user's part: run the bookmark collection weekly, do the source review when it comes up, and open the ad before
applying (ten seconds). When a check finds a new kind of mistake, it becomes a new rule check.

What the final review (December 2026) knew about and chose not to change, with the reason for each, is in
[left-as-it-is.md](left-as-it-is.md).

## The internet is closing to bots

More sites block robots and AI crawlers, put pages behind logins, and detect automated browsers. Job ads are a
partial exception: employers pay to have them seen, most career sites mark ads up for machines (schema.org
JobPosting), and recruitment systems publish feeds. The app reads a few hundred pages a day for one person (in a browser, without images, fonts or video) and
respects robots rules, which is not what the blocking aims at.

If it gets worse, the bookmark collection still works (it is the user browsing, not a bot), and an ad can always be
pasted. Most of the app's value never touches the web: the career database, fit and rank, drafting, fact checks,
tracking. Worst case, gathering becomes more manual and the rest stays.

## If the model use gets too high

Most of what the app spends on a model goes to finding jobs, not to writing: every listing is screened (twice when
the first screening would drop it), every kept ad is read, every read ad is scored. Measured in December 2026,
writing was about an eighth of the output. If the app starts to crowd the plan's limits, the levers are, cheapest
and safest first:

1. Switch off job sources that have never produced a job worth a letter (the source review every four weeks is the
   place; no code).
2. Set ads two levels above yours aside before they are scored (`jobs.level_cap` already knows which).
3. Lower the effort for the mechanical steps (screening, reading ads, picking links off a page) under Settings →
   Model and effort for each step.
4. Make screening stricter, and watch the weekly proof's misses for a few weeks afterwards.

The numbers behind each, and which sources, are in the personal note `data/notes/2026-12-11-if-model-use-gets-too-high.md`
(not in git). None of it is switched on.

## Fit and rank

Two scores, kept apart so nothing counts twice:

- **Fit** (`jobs.score`, the model): could you get this job? How well you meet what the ad asks for. The fit prompt
  never sees where the job is, the employer's size, or whether it's the kind of job you want. Verdicts made this way
  carry `basis: 2` (`jobs.FIT_BASIS`).
- **Rank** (`rank.py`): is it worth your time? The fit less points for what the fit leaves out. The job list,
  Today, auto-drafting and "most urgent" all use the rank. Each job shows one number, its rank; the fit is on hover.

The deductions (`rank.py`):

| Constant | Value | Meaning |
|---|---|---|
| `PER_KM` | 0.25 | points per km from home, straight line, up to the distance limit (Aarhus 40 km = −10) |
| `UNKNOWN_PLACE_POINTS` | 10 | a place the app can't measure (what a job in Aarhus costs); abroad costs as much as the limit |
| `ROLE_POINTS` | related 7, outside 30 | the kind of job, from the fit verdict's `role_match` |
| `DEALBREAKER_POINTS` | 40 | a deal-breaker that isn't about place |
| `SIZE_POINTS` | off by default | big employers; switched in Profile → About you |

Related thresholds: `MATCH_FLOOR` in `web/app.py` (Today shows jobs ranked 55+), `rank.POOR_BELOW` (below 50 goes
last in "most urgent"), `health.PROOF_MISS` (55: a screened-out job worth reading). Too far is a filter, not points
(`jobs.too_far`): beyond the distance limit, a main workplace beyond it, abroad, and unknown work mode counting as on
site. A rank never goes below 0.

A rank badge has its own colours (`rank.STRONG_FROM` and the rest): green from 60 (apply), blue from 50 (worth a
letter), orange from 40 (a stretch, mostly mid-level jobs), grey below. The fit's 80/65/50 don't fit a rank: it starts
at the fit and only goes down, so the best jobs rank 60–75 and a fit-scale green would never show.

## Changing the numbers

1. **Find the right numbers by choosing between pairs.** Ask Claude Code to show pairs of made-up jobs that differ in
   one thing (distance, employer size, kind of job), one with the drawback at fit 80 and the other without it at a
   lower fit. Where you switch from one to the other is what that drawback is worth in fit points. This is how the
   current numbers were set (2026-11-28); see the personal note for the answers.
2. **Change the constant** in `rank.py` and the expected numbers in `tests/test_rank.py`; run the tests. Ranks are
   computed on every page load, so a change takes effect at once, with no model calls and no re-scoring.
3. **Changing what the fit prompt weighs is different:** bump `jobs.FIT_BASIS` and re-score open jobs (one model call
   each, about 25k tokens). Do it in small steps when the plan has room.
