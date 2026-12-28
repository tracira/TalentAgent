<p align="center">
  <img src="app/assistant/static/favicon.svg" width="88" height="88" alt="TalentAgent">
</p>

<h1 align="center">TalentAgent</h1>

<p align="center">
  <strong>Semantic job matching, with an agent on top</strong><br>
  Paste your background, get the open jobs closest to it, see which skills you have and which you lack, and keep asking.
</p>

<p align="center">
  <a href="https://github.com/tracira/TalentAgent/actions/workflows/ci.yml"><img src="https://github.com/tracira/TalentAgent/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-0b6b75?style=flat-square" alt="MIT License"></a>
  <img src="https://img.shields.io/badge/Python-3.12-0b6b75?style=flat-square" alt="Python 3.12">
  <img src="https://img.shields.io/badge/FastAPI-async-0b6b75?style=flat-square" alt="FastAPI">
  <img src="https://img.shields.io/badge/PostgreSQL_17-pgvector-0b6b75?style=flat-square" alt="PostgreSQL 17 with pgvector">
  <img src="https://img.shields.io/badge/Redis-7-0b6b75?style=flat-square" alt="Redis 7">
  <img src="https://img.shields.io/badge/Kafka-4.3-0b6b75?style=flat-square" alt="Kafka 4.3">
  <img src="https://img.shields.io/badge/LangGraph-Agent-0b6b75?style=flat-square" alt="LangGraph agent">
</p>

<p align="center">
  <a href="#preview">Preview</a> ·
  <a href="#features">Features</a> ·
  <a href="#how-it-flows">How it flows</a> ·
  <a href="#performance">Performance</a> ·
  <a href="#running-it-locally">Running it locally</a> ·
  <a href="#api">API</a> ·
  <a href="https://tracira.github.io/portfolio/talentagent/">Project page</a>
</p>

---

## Preview

<a href="docs/assets/results.png"><img src="docs/assets/results.png" width="100%" alt="Ranked jobs, each with the skills the profile has and the ones the posting also asks for"></a>

<table>
  <tr>
    <td width="50%" align="center" valign="top">
      <a href="docs/assets/home.png"><img src="docs/assets/home.png" width="100%" alt="Start page: a headline and one field for your background"></a><br>
      <b>Start with your background</b>
    </td>
    <td width="50%" align="center" valign="top">
      <a href="docs/assets/grafana-cache.png"><img src="docs/assets/grafana-cache.png" width="100%" alt="Grafana dashboard of the match cache"></a><br>
      <b>Match cache under test traffic</b>
    </td>
  </tr>
</table>

<details>
<summary>API dashboard and phone layout</summary>

<a href="docs/assets/grafana-api.png"><img src="docs/assets/grafana-api.png" width="100%" alt="Grafana panels with request rate and latency"></a>

<table>
  <tr>
    <td width="50%" align="center" valign="top">
      <a href="docs/assets/mobile-results.png"><img src="docs/assets/mobile-results.png" width="60%" alt="Matches on a phone"></a><br>
      <b>Matches on a phone</b>
    </td>
    <td width="50%" align="center" valign="top">
      <a href="docs/assets/mobile-profile.png"><img src="docs/assets/mobile-profile.png" width="60%" alt="Editing the profile on a phone"></a><br>
      <b>Editing the profile</b>
    </td>
  </tr>
</table>

</details>

The profile in these pictures is made up. The dashboards show a few minutes of test traffic on one
laptop, not the benchmark below.

---

## Features

Keyword search misses a job that describes the same work in other words, and it happily offers a
staff role to a student. TalentAgent compares meaning, then corrects for skills and level.

### Matching by meaning

> A profile goes in; ranked open jobs come out, each with what you have and what you are missing.

- **Local embeddings.** `bge-small-en-v1.5` runs on ONNX Runtime on the CPU. A profile's vector is
  computed when it is saved, so a search only reads it.
- **Two stages.** An HNSW index returns the 100 nearest open jobs, then each is rescored:
  `0.97 * similarity + 0.03 * skill overlap - 0.04 * level gap`. Rare skills weigh more.
- **Filters that read postings.** Remote and location filters run inside the search, and "United
  States" also finds "Austin, TX". One role posted in several cities takes one place.
- **Fresh jobs.** A daily sync reads public Greenhouse and Lever boards, adds what changed and closes
  what is gone.

```text
1. Software Engineer, Infrastructure        Databricks · Mountain View, California
   You have        Python, AWS, Docker, Terraform
   Also asks for   Databricks, Azure, Google Cloud Platform, Kubernetes, ...
```

### An agent that asks before it writes

> Chat with it instead of filling in forms. It searches freely and changes nothing on its own.

- **LangGraph loop, three tools.** Claude can search, save your profile and record an application.
- **Human approval.** A write stops the graph until you press Confirm. Job postings are text from
  outside, so this is enforced in code, not only in the prompt.
- **No invented jobs.** Only a job found in the same conversation can be recorded.
- **Optional.** The page works without a Claude sign-in; nothing is ever sent to an employer.

<p align="center">
  <img src="docs/assets/confirm.png" width="100%" alt="A job row asking to confirm before the application is recorded">
</p>

### Cached, without going stale

> Repeated searches come from Redis, and a change still shows up quickly.

- **Versioned keys.** A profile change shows on the next read, a job change within 60 seconds.
- **No stampede.** One process computes a missing result while the others wait, and right after a job
  change a recent result may be served once more while it is recomputed.
- **Degrades safely.** A circuit breaker skips Redis when it is down; requests go to Postgres.

The `X-Cache` header says `hit`, `stale`, `miss` or `bypass`. Design:
[ADR 0004](docs/adr/0004-versioned-match-cache.md),
[ADR 0009](docs/adr/0009-serve-stale-while-refreshing.md).

### Events that survive crashes, and a way to see them

> Slow work leaves the request path, and losing a process loses nothing.

- **Transactional outbox.** A change and its event are written in one transaction, then relayed to
  Kafka ([ADR 0005](docs/adr/0005-event-pipeline.md)).
- **Idempotent consumers.** Analytics, notification and cache invalidation; a repeat delivery is
  recognised and dropped.
- **Crash tested.** `make chaos` kills real worker processes at six points. In
  [the last full run](loadtest/reports/m4-chaos.md), 1,002,000 events went through 120 runs with none
  lost or counted twice.
- **Dead letters.** `make dlq-replay GROUP=analytics TOPIC=talent.job.v1` sends them again
  (`DRY=1` only lists them).
- **Observability.** Three Grafana dashboards and six Prometheus alerts with
  [runbooks](docs/runbooks/README.md). `make drill` breaks a throwaway stack and
  [times each alert](loadtest/reports/m5-alerts.md). Alerts are shown, not sent.

---

## How it flows

```mermaid
sequenceDiagram
    autonumber
    actor U as You
    participant W as Job-search page
    participant A as FastAPI
    participant R as Redis
    participant D as PostgreSQL + pgvector
    participant O as Outbox relay
    participant K as Kafka
    participant C as Consumers

    U->>W: Paste your background
    W->>A: Save profile
    A->>A: Extract skills, embed
    A->>D: Profile and event, one transaction
    W->>A: Get matches
    A->>R: Look up by versions
    alt cached
        R-->>A: Result
    else not cached
        A->>D: HNSW recall
        A->>A: Rerank by skills and level
        A->>R: Store
    end
    A-->>W: Ranked jobs
    O->>D: Read unpublished events
    O->>K: Publish
    K->>C: Count, notify, invalidate
```

## Tech stack

| Layer | Technology | Used for |
| :--- | :--- | :--- |
| API | Python 3.12, FastAPI, Pydantic, SQLAlchemy | Profiles, matches, applications, JWT auth |
| Retrieval | ONNX Runtime, `bge-small-en-v1.5`, pgvector HNSW | Embeddings and nearest-job search |
| Data | PostgreSQL 17, Alembic | Jobs, profiles, outbox, idempotency ledger |
| Cache | Redis 7 | Versioned match results |
| Events | Kafka 4.3, AWS Lambda | Analytics, notifications, invalidation |
| Agent | LangGraph, Claude API | Chat with tool calling and approval |
| Web | Plain HTML, CSS and JavaScript | The job-search page, no build step |
| Operations | Prometheus, Grafana, k6, Docker Compose, Terraform, GitHub Actions | Monitoring, load tests, deployment, CI |

The notification Lambda is tested against moto and has not been run on AWS.

## Performance

Load tests ran on AWS on 2026-12-26: one `m6i.xlarge` (4 vCPU) holding 19,859 jobs, k6 on a second
machine, median of three runs ([latency](loadtest/reports/latency.md),
[throughput](loadtest/reports/throughput.md)). A rate counts if p95 stays under 100 ms, errors under
0.1% and the load generator skips nothing.

| | First run | After tuning |
| :--- | ---: | ---: |
| p95 at 200 requests/s, cache off | 152 ms | 9.5 ms |
| Highest rate, cache off | 175/s | 300/s |
| Highest rate, cache on | 700/s | 1,200/s |

On 60 held-out profiles the ranking scores NDCG@10 0.699, against 0.572 for keyword search with the
same job-level rule (difference +0.128, 95% CI +0.063 to +0.194) and 0.521 without it. The protocol
was [written before the run](eval/holdout.md). The grades come from an LLM and nobody has
spot-checked them, so treat this as provisional ([report](eval/reports/relevance-holdout.md)). An
earlier run on 30 other profiles, before the ranking read job levels, was
[inconclusive](eval/reports/relevance.md).

---

## Running it locally

### Requirements

| Tool | Needed for |
| :--- | :--- |
| Docker with Compose v2 | Postgres, Redis, Kafka |
| [uv](https://docs.astral.sh/uv/) | Python 3.12 and the dependencies |
| make | The commands below |
| Claude sign-in (optional) | The chat box only |

### 1. Start the services and load jobs

```bash
make up       # Postgres, Redis and Kafka, migrated
make model    # the embedding model, once (about 134 MB)
make sync     # load current jobs
```

### 2. Start the API

```bash
make run      # localhost:8000, API docs at /docs
```

In another terminal, for events and notifications:

```bash
make workers
```

### 3. Open the page

```bash
make assistant   # http://127.0.0.1:8080
```

For the chat box, sign in first. What you type, your profile and the jobs found are then sent to
Anthropic and billed to your account:

```bash
ant auth login   # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart
```

`TA_ASSISTANT_MODEL` picks the model (default `claude-opus-5-6`; `claude-haiku-5-5` costs far less).
The page has no sign-in of its own, so keep it on your machine. It can also run on a deployed
instance, reachable only through AWS port forwarding
([runbook](docs/runbooks/deploy.md#the-job-search-page-optional)).

To run everything in containers instead, use `make stack`: Prometheus is then on `localhost:9090` and
Grafana on `localhost:3000`. `make help` lists every target and `make test` runs the tests.

### Common problems

| Symptom | What to do |
| :--- | :--- |
| A port is already in use during `make up` | Set `TA_PG_PORT`, `TA_REDIS_PORT` or `TA_KAFKA_PORT` (defaults 5433, 6380, 9094) and the matching address in `.env` |
| Port 8080 is taken | `uv run uvicorn app.assistant.web:create_app --factory --host 127.0.0.1 --port 8081` |
| The API stops at start-up asking for `TA_JWT_SECRET` | `make secret` writes one to `.env` |
| No jobs match | Run `make sync`, then try without the location filter |
| The chat box is missing | Sign in to Claude and restart `make assistant` |
| Chat says the credit balance is too low | Add credit to the Console account; a claude.ai subscription does not count |

<details>
<summary>Job data: the daily sync and the 20,000-job corpus</summary>

The boards are listed in [config/job_sources.toml](config/job_sources.toml) (no login, no scraping of
LinkedIn). The six there hold about 2,850 jobs; the first run takes about 3.5 minutes on a laptop and
later ones seconds.

```bash
make sync-check                                    # fetch and report only
make sync ONLY="greenhouse:stripe lever:palantir"  # a subset
```

To add a company, take the board token from the end of its careers page address and add a
`[[sources]]` entry. A board that fails is skipped. A run that would close more than half of a
company's open jobs (ten or more) closes none; if they really are gone, run
`uv run python -I scripts/sync_jobs.py --allow-mass-close`.

On macOS, `make schedule-on` runs the sync every day at 10:00 (`HOUR=8 MINUTE=30` to change), and
`schedule-status`, `schedule-run` and `schedule-off` manage it. It runs a copy installed under
`~/Library/Application Support/TalentAgent`, so run `schedule-on` again after changing the code or the
config. The log is `~/Library/Logs/TalentAgent-sync.log`.

For benchmarks, `make ingest` imports 20,000 postings from the Kaggle dataset
[arshkon/linkedin-job-postings](https://www.kaggle.com/datasets/arshkon/linkedin-job-postings) by
Arsh Koneru (2023 and 2024 postings,
[CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/); keep the data and database dumps out
of git). Unzip it so that the file is at `data/kaggle-linkedin/postings.csv`, try
`make ingest-check`, then `make ingest`. `DATA=` and `LIMIT=` change the file and size.

</details>

## API

Every `/v1` request needs a bearer token (JWT, HS256). `make run` writes a random `TA_JWT_SECRET` to
`.env` the first time, and `make token SUB=alice` (add `ADMIN=1` for the admin role) prints a token.

| Request | Meaning |
| :--- | :--- |
| `PUT /v1/candidates/{id}/profile` | Create (201) or replace (200) a profile |
| `GET /v1/candidates/{id}/matches?limit=&remote=&location=` | Best open jobs, with matched and missing skills |
| `DELETE /v1/candidates/{id}` | Remove the profile and its applications |
| `POST /v1/jobs`, `PATCH /v1/jobs/{id}` | Add or edit a posting (admin) |
| `POST /v1/applications` | Apply; needs an `Idempotency-Key`, a retry returns the same application |
| `/livez`, `/readyz` | Process is up; 503 if Postgres is down, `degraded` if only Redis is |
| `/metrics` | Prometheus; do not expose it publicly |

Errors are `application/problem+json` (RFC 9457). A candidate that belongs to someone else answers 404.

## Deploying

Terraform for one EC2 instance and a load generator, a production Compose file with TLS, and no SSH.
See the [deploy runbook](docs/runbooks/deploy.md) and
[ADR 0007](docs/adr/0007-deployment-and-load-testing.md).

## Layout

```text
TalentAgent
├── app/          # API, job-search page, cache, events, matching, workers
├── config/       # which job boards to sync
├── deploy/       # Compose, Terraform, Caddy, Prometheus, Grafana
├── docs/         # decision records, runbooks, code walkthroughs in Chinese (M0 to M7)
├── eval/         # profiles, grading rubric, grades and reports
├── lambdas/      # the notification function
├── loadtest/     # k6 scripts and reports
├── migrations/   # Alembic
├── scripts/      # import, sync, evaluation, benchmarks, drills
└── tests/        # unit, integration and crash tests
```

CI runs lint, type checks, tests against real Postgres, Redis and Kafka, migration, alert rule and
Terraform tests and security scans, then builds the image. The full crash test runs nightly.

## License

TalentAgent's own code and documentation are under the [MIT License](LICENSE). What it uses keeps
its own terms:

| Part | License or terms |
| --- | --- |
| Code, documentation, skill vocabulary, evaluation profiles | [MIT](LICENSE) |
| Embedding model, [bge-small-en-v1.5](https://huggingface.co/BAAI/bge-small-en-v1.5) | MIT |
| Kaggle job data (not included here) | CC BY-SA 4.0 |
| Job titles and company names in the evaluation data and screenshots | Belong to their owners |
| PostgreSQL, pgvector | PostgreSQL License |
| Redis 7.4 | RSALv2 or SSPLv1 |
| Kafka, kafka_exporter, Prometheus, Caddy | Apache-2.0 |
| Grafana, k6 | AGPL-3.0 |
| Python packages | Listed one by one in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) |

## Contributing

[Contributing](CONTRIBUTING.md) · [Code of conduct](CODE_OF_CONDUCT.md) ·
[Security](SECURITY.md) · [Support](SUPPORT.md) · [Changelog](CHANGELOG.md) ·
[Citation](CITATION.cff)
