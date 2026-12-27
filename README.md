# TalentAgent

Semantic job matching engine.

**Status: M6 (deployment and load-test tooling).** A daily sync from public job boards fills the job
table, and an authenticated API matches candidate profiles against it, caching results in Redis.
Changes are published through an outbox to Kafka, where consumers count them, send a notification and
invalidate the cache. Prometheus watches all of it, with alerts, runbooks and Grafana dashboards. The
stack has been deployed to AWS with Terraform and load-tested there ([Deploying](#deploying)).

On 60 held-out profiles the ranking scores NDCG@10 0.699 against 0.572 for keyword search given the
same job-level rule (+0.128, 95% CI +0.063 to +0.194), and 0.521 without it. The protocol was written
before the run ([eval/holdout.md](eval/holdout.md)). Grades are from an LLM and have not been
spot-checked by a person, so treat this as provisional. An earlier run on 30 other profiles, before
the ranking read job levels, was inconclusive. See
[the held-out report](eval/reports/relevance-holdout.md) and
[the earlier one](eval/reports/relevance.md).

## Requirements

Docker with Compose, [uv](https://docs.astral.sh/uv/), make.

## Quick start

```bash
make up       # Postgres, Redis and Kafka, migrated
make model    # the embedding model, once (about 134 MB)
make sync     # load current jobs
make test
make run      # API on localhost:8000, docs at /docs
make workers  # in another terminal: the outbox relay and the consumers
```

`make up` starts Postgres (pgvector) on `localhost:5433`, Redis on `localhost:6380` and Kafka on
`localhost:9094`, then migrates. The non-default ports avoid clashing with services installed on the
host. To change them, set `TA_PG_PORT` / `TA_REDIS_PORT` / `TA_KAFKA_PORT` for Compose and the
matching addresses in `.env`.

`make stack` runs everything in containers: the API, the workers, Prometheus on `localhost:9090` and
Grafana on `localhost:3000`. `make help` lists every target.

## Job-search page

A web page on top of the API: paste your background, see matching jobs and record where you
applied, or ask for it in a chat. It is for your own machine only.

```bash
make run         # the API
make assistant   # in another terminal: http://127.0.0.1:8080
```

The form, filters and buttons work on their own. The chat uses Claude, through LangGraph, and needs
a sign-in. What you type, your profile and the jobs found are sent to Anthropic and billed to your
account:

```bash
ant auth login   # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart
```

`TA_ASSISTANT_MODEL` picks the model (default `claude-opus-5-6`; `claude-haiku-5-5` costs far less).
Saving the profile and recording an application wait for your Confirm, and nothing is ever sent to
an employer. How it works: [docs/M7_GUIDE.md](docs/M7_GUIDE.md) (Chinese).

## Loading job data

The jobs come from the Kaggle dataset
[arshkon/linkedin-job-postings](https://www.kaggle.com/datasets/arshkon/linkedin-job-postings).
It needs a Kaggle login. It is a snapshot of postings listed in 2023 and 2024 (last updated on
Kaggle about two years ago), so the jobs are historical. The license is
[CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/): credit the author (Arsh Koneru)
if you show the data, keep the data out of git, and do not redistribute database dumps made from it.

1. Download it (the main file is about 517 MB) and unzip it into a **new, empty** folder so that the
   file is at `data/kaggle-linkedin/postings.csv`. (`data/` is git-ignored.)
2. `make model` downloads the embedding model into `models/` (about 134 MB, checksum-verified).
3. `make ingest-check` is a dry run: it cleans, de-duplicates and samples the file, then prints how
   many rows were rejected and why, and how many jobs match at least one known skill. It needs no
   database or model.
4. `make ingest` imports 20,000 jobs. Run it again and nothing changes: rows whose content, model
   and skill vocabulary are unchanged are skipped, so an interrupted run simply resumes.

Another file name or size: `make ingest DATA=path/to/file.csv LIMIT=5000`.
If the file's columns differ, the importer stops and prints the columns it found.

## Daily job sync

`make sync` keeps the job table current. It reads the public job boards of the companies listed in
[config/job_sources.toml](config/job_sources.toml) (Greenhouse and Lever; no login and no scraping
of LinkedIn), imports jobs that are new or changed, and closes jobs that are no longer listed.
Run it once a day.

```bash
make sync-check                                  # fetch and report; no database or model
make sync                                        # needs `make up` and `make model`
make sync ONLY="greenhouse:stripe lever:palantir"  # a subset
```

- The six boards in the config hold about 2,850 jobs. The first run embeds them all (about 3.5
  minutes on a laptop). Later runs take seconds, because unchanged jobs are skipped.
- **Adding a company:** open its careers page. If the address contains `greenhouse.io` or
  `lever.co`, the last part is the board token. Add a `[[sources]]` entry and try
  `make sync-check ONLY=greenhouse:<token>`.
- **Safety:** a board that fails or answers with something that is not a job feed is skipped and its
  jobs are left alone. A run that would close more than half of a company's open jobs (when it has
  ten or more) closes none of them and says so; if the jobs really are gone, run
  `uv run python -I scripts/sync_jobs.py --allow-mass-close`.
- **Exit code** is 0 when every board synced, 1 if one failed or was held back. The other boards are
  synced either way.

### Running it every day (macOS)

```bash
make schedule-on               # every day at 10:00; HOUR=8 MINUTE=30 to change
make schedule-status           # next setting, last exit code, end of the log
make schedule-run              # run it now
make schedule-off              # remove it
```

macOS does not let background jobs read `~/Downloads`, `~/Desktop` or `~/Documents`, so
`schedule-on` installs a copy (code, config, model; about 300 MB) under
`~/Library/Application Support/TalentAgent`, and a launchd agent runs that copy.
**Run `make schedule-on` again after changing the code or `config/job_sources.toml`.**

The job starts Docker Desktop and Postgres if they are not running, and stops Postgres again if it
was stopped before. A run missed while the Mac slept happens when it wakes; a run missed while it was
powered off is skipped, and the next one catches up. The log is `~/Library/Logs/TalentAgent-sync.log`;
a failed run also raises a macOS notification.

## Deploying

Terraform for one EC2 instance and a load generator, a production Compose file with TLS, and k6
tests with a script that judges the latency and throughput goals
([runbook](docs/runbooks/deploy.md), [ADR 0007](docs/adr/0007-deployment-and-load-testing.md)).

Measured on AWS on 2026-12-26, one `m6i.xlarge` (4 vCPU) holding 19,859 jobs, driven from a
`c6i.xlarge`, median of three runs:

| | before tuning | after |
|---|---|---|
| p95 at 200 requests/s, cache off | 152 ms | 9.5 ms |
| Highest rate, cache off | 175/s | 300/s |
| Highest rate, cache on | 700/s | 1,200/s |

A rate counts only with p95 under 100 ms, errors under 0.1% and no request skipped by the load
generator. Reports: [latency](loadtest/reports/latency.md),
[throughput](loadtest/reports/throughput.md).

## API

Every `/v1` request needs a bearer token (JWT, HS256). `make run` writes a random `TA_JWT_SECRET` to
`.env` the first time, and `make token SUB=alice` (add `ADMIN=1` for the admin role) prints a token
for local use.

| Request | Meaning |
|---------|---------|
| `PUT /v1/candidates/{id}/profile` | Create (201) or replace (200) a profile; skills and vector are computed now |
| `GET /v1/candidates/{id}/matches?limit=&remote=&location=` | Best open jobs, with matched and missing skills |
| `DELETE /v1/candidates/{id}` | Remove the profile and its applications |
| `POST /v1/jobs`, `PATCH /v1/jobs/{id}` | Add or edit a posting (admin) |
| `POST /v1/applications` | Apply; needs an `Idempotency-Key`, a retry returns the same application |
| `/livez`, `/readyz` | Process is up; 503 if Postgres is down, `degraded` if only Redis is |
| `/metrics` | Prometheus; do not expose it publicly |

Errors are `application/problem+json` (RFC 9457). A candidate that belongs to someone else answers
404.

### Caching

Match results are cached in Redis for up to five minutes, versioned by the profile and by the job
table ([ADR 0004](docs/adr/0004-versioned-match-cache.md)). A change to a profile is visible on the
next read. A job change is visible within 60 seconds: the cache-invalidator applies job changes at
most once per 30 s, and a result computed less than `TA_CACHE_STALE_S` ago is still served once
while it is computed again, so that a change does not send every request to Postgres at the same
moment ([ADR 0009](docs/adr/0009-serve-stale-while-refreshing.md)). The `X-Cache` header says `hit`,
`stale`, `miss` or `bypass` (cache off or Redis unreachable; the request is answered from Postgres).
Set `TA_CACHE_ENABLED=false` to turn it off.

On one machine with 20K jobs, a hit takes 2 ms against 10 ms for a miss (p50), and one worker serves
2,256 requests a second if every one hits, against 385 without the cache
([details](loadtest/reports/m3-cache.md)). On AWS, with Zipf-distributed candidates and a job edit a second, the cache takes the highest rate
from 300 to 1,200 requests a second ([report](loadtest/reports/throughput.md)).

### Events

Every change to a job, profile or application is written to an outbox in the same transaction, then
published to Kafka by the relay ([ADR 0005](docs/adr/0005-event-pipeline.md)). Three consumers read
it:

| Consumer | Does |
|----------|------|
| analytics | counts events per day in `analytics_daily`, each event once (searches too) |
| notification | calls the Lambda in [lambdas/notify](lambdas/notify/handler.py) for each application |
| cache-invalidator | invalidates cached matches: job changes at most once per 30 s, and profile changes again in case the API could not |

Messages that cannot be handled go to a dead-letter topic:

```bash
make dlq-replay GROUP=analytics TOPIC=talent.job.v1 DRY=1   # list them
make dlq-replay GROUP=analytics TOPIC=talent.job.v1         # send them back
```

Without `TA_NOTIFY_LAMBDA` the notification consumer only logs, so nothing is sent from your machine.
The function is tested against moto's fakes of DynamoDB and SES and has not been run on AWS.

`make chaos` kills real worker processes at six points and checks that nothing is counted twice or
lost ([report](loadtest/reports/m4-chaos.md)); `make test` runs one small round of it.

### Alerts and dashboards

With `make stack`, Grafana shows three dashboards (API, cache, event pipeline) without a login, and
Prometheus evaluates six alerts, each with a [runbook](docs/runbooks/README.md):

| Alert | Fires when |
|-------|------------|
| `MatchLatencyHigh` | p95 of the match endpoint over 100 ms for 5 minutes |
| `ErrorRateHigh` | more than 1% of requests 5xx for 5 minutes |
| `OutboxBacklog` | an event has waited over 60 s to be published |
| `ConsumerLagGrowing` | a consumer's lag has kept rising for 10 minutes |
| `DeadLetters` | anything new in a dead-letter topic |
| `TargetDown` | a process cannot be scraped |

Alerts are shown, not sent: there is no Alertmanager. `make drill` breaks a throwaway copy of the
stack and records how long each alert takes ([report](loadtest/reports/m5-alerts.md));
`make alerts-test` checks the rules without breaking anything. See
[ADR 0006](docs/adr/0006-observability-and-hardening.md).

### Checks

CI runs lint, types, tests with a coverage floor, reversible migrations, the alert rule tests,
`pip-audit`, a Trivy secret scan, and builds and scans the image. The full fault matrix runs nightly.
`make audit` and `make scan` do the scans locally. The containers run as a non-root user with a
read-only file system and no Linux capabilities.

## Evaluation and benchmarks

```bash
uv run python -I scripts/evaluate.py --help   # snapshot, pool, grade, tune, report, spotcheck, gate
uv run python -I scripts/bench.py --help      # 20K-job corpus, ANN recall, load test, cache
```

The job snapshot stays in `data/` (git-ignored); profiles, grades, chosen settings and reports are
committed under `eval/` and `loadtest/reports/`. CI fails if NDCG@10 on the dev profiles drops by more
than 0.02.

## Layout

```
app/
  api/          routes and request/response schemas
  assistant/    the job-search web page: a LangGraph chat loop that calls the API
  core/         settings, logging, middleware, auth, errors, metrics
  db/           engine, table definitions, queries
  cache/        match cache: versioned keys, single flight, circuit breaker
  events/       event schemas, outbox, relay, Kafka setup, search events, dead-letter replay
  workers/      the analytics, notification and cache-invalidator consumers
  embeddings/   pinned model spec, ONNX encoder, embedding text
  matching/     skill vocabulary and extraction, recall, rerank
  evaluation/   relevance metrics and the committed evaluation data
  ingest/       cleaning, sampling, importing, job boards (ats.py), daily sync (sync.py)
config/         job_sources.toml: which company boards to sync
migrations/     Alembic (0001 pgvector, 0002 core tables, 0003 event tables, 0004 job sources)
eval/           profiles, grading rubric, grades, chosen settings, report
loadtest/       benchmark reports
lambdas/        notify: the function that sends the email
scripts/        fetch_model, ingest, sync_jobs, schedule, daily_sync, dev_token, evaluate, bench,
                replay_dlq, drill
tests/          unit (no services), integration (Postgres, Redis, Kafka, the model), chaos
deploy/         Compose, Prometheus rules and Grafana dashboards
docs/           milestone guides (Chinese), architecture decision records and runbooks
```
