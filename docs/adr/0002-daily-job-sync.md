# ADR 0002: Daily job sync from public job boards

- Status: accepted
- Date: 2026-12-21

## Context

The Kaggle data (ADR 0001) is a 2023 to 2024 snapshot. The project wants current jobs, refreshed once
a day; real time is not needed. LinkedIn was ruled out: its user agreement prohibits scraping, a 2022
court ruling in hiQ v. LinkedIn found a breach of it, and the usual open-source scrapers depend on
pools of accounts and proxies to get around rate limits and bans.

## Decisions

**1. Read the public job boards of Greenhouse and Lever.**
Both publish a company's open jobs as JSON with no authentication, for the company's own careers page.
Lever's documentation says published postings are public and may be scraped by third parties.
Checked against the documentation and live responses on 2026-12-21:

- Greenhouse: `GET boards-api.greenhouse.io/v1/boards/{board}/jobs?content=true` returns every job in
  one response (no paging). `content` is HTML, entity-escaped. The list response has no rate limit
  stated beyond "may be rate limited".
- Lever: `GET api.lever.co/v0/postings/{board}?mode=json&skip=&limit=`; an empty page ends the list.
  `descriptionPlain` holds only the opening and body: the requirements are in `lists`, so the
  description is built from body, lists and closing text. `workplaceType` is `onsite` in practice, not
  `on-site` as documented.

Companies are listed by hand in `config/job_sources.toml`; there is no way to enumerate all boards.

**2. One run a day, polling.** Neither service pushes. A run takes seconds when nothing changed because
the import skips unchanged rows (ADR 0001, decision 2).

**3. A job missing from its board's list is closed.** `jobs.source` ("greenhouse:anthropic") says which
board a row came from; `closed_at` is set when a sync closes it. A job that returns is reopened, but
only if `closed_at` is set: a job closed any other way stays closed.

**4. Closing is guarded.** Lever's `spotify` board answered `200` with an empty list. If that were a
feed outage, "everything is missing" would close every job of the company. So:

- a response that is not shaped like a feed (no `jobs` list, not a list, not JSON, redirect, 4xx) is an
  error, never an empty list, and the source is left untouched;
- a run that would close more than half of a source's open jobs, when it has at least ten, closes none
  and reports `close_refused`. The 50% and ten are judgement, not measurement. `--allow-mass-close`
  lifts the guard for a real mass closure.

**5. Sources are independent.** One failing board does not stop the others. Database errors are not
caught: they hit every source, so the run stops. The script exits 1 if any board failed or was held
back, so a scheduler notices.

**6. Polite and bounded.** One request at a time with a one-second pause, retries on timeouts, 429 and
5xx with backoff (honouring `Retry-After`, at most 60 s), a 64 MB response cap, no redirects, and a
generic `User-Agent`. No conditional requests: one request per board per day does not need them.

**7. Same cleaning as the Kaggle data.** Two changes came from the real boards. `<hr>`,
`<blockquote>`, `<pre>`, `<header>` and `<footer>` now break lines. Greenhouse's `content` is escaped
once as a whole, so the adapter unescapes it before cleaning; without that, entities written inside
the HTML (`&nbsp;`, `&amp;`) stayed in 2,310 of 2,835 stored descriptions. The first check looked
only for leftover tags and missed them; `make sync-check` now counts entities too.

**8. `url` is not part of `content_hash`.** A link-only change does not re-embed a job, and is not
picked up until the content changes. Greenhouse and Lever links are stable.

**9. `httpx` is now a runtime dependency** (it was dev-only). It is already in the lockfile.

**10. Schedule with launchd, from a copy outside the project folder.**
A launchd agent gets `Operation not permitted` when it reads a file under `~/Downloads` (checked on
macOS 26). Instead of widening the permissions of the Python interpreter, or requiring the repository
to move, `scripts/schedule.py` copies what the job needs to `~/Library/Application Support/TalentAgent`
and builds a virtualenv there from uv's cache. The cost is that the copy goes stale until
`make schedule-on` is run again. A scheduler inside Docker Compose would avoid that and fit the EC2
deployment better, but needs the model in the image; revisit when the API image carries it (M2).

## Measurements

Six boards (Anthropic, Stripe, Databricks, Figma, Airbnb on Greenhouse; Palantir on Lever), arm64 Mac,
CPU only, real model, a temporary database:

| Check | Result |
|-------|--------|
| First sync | 2,852 jobs inserted from 2,865 fetched, 3 min 23 s; 13 not English |
| Second sync | 15.7 s, 2,851 unchanged |
| A planted job missing from the feed | closed, `closed_at` set, other boards untouched |
| A planted changed hash | that one job updated and embedded again |
| Skills | 97.4% of jobs have at least one extracted skill (6.8 on average): these are tech companies |
| Tests | 158 pass: 14 sync tests on a real database, and the HTTP retry, paging and size-cap paths offline |

## Known limits

- **The same role is stored once per location.** Stripe posts an identical description for each
  location, so a job's nearest neighbour can be its own copy (similarity 1.000). The jobs are not
  merged on purpose, since their locations differ. Ranking (M2) should collapse results with the same
  `duplicate_key`.
- The boards are tech companies. The skill vocabulary fits them, but the mix is narrow.
- Job descriptions are the companies' text. They are used here for matching; do not republish them.
- The schedule is for one Mac. Deployment needs its own.
- The Docker image has not been rebuilt with `httpx`; the next build installs it, and nothing in the
  image uses it yet.
