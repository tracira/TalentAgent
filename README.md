# TalentAgent

Semantic job matching engine.

**Status: M1 (data layer) plus a daily job sync.** Schema, import pipeline, skill vocabulary, embeddings and a daily sync from public job boards are in place. Matching, caching and events are not.

## Requirements

Docker with Compose, [uv](https://docs.astral.sh/uv/), make.

## Quick start

```bash
make up
make test
make run
```

`make up` starts Postgres (pgvector) on `localhost:5433` and Redis on `localhost:6380`, then migrates.
The non-default ports avoid clashing with services installed on the host. To change them, set
`TA_PG_PORT` / `TA_REDIS_PORT` for Compose and the matching URLs in `.env`.

`make stack` runs the API in a container too. `make help` lists every target.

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
- **Scheduling** is not set up by this repo. On a machine that stays on, a crontab line such as
  `0 4 * * * cd /path/to/TalentAgent && make sync >> sync.log 2>&1` does it (cron needs `uv` on its
  `PATH`). A laptop that is asleep at 04:00 skips that day; the next run catches up.

## Endpoints

| Path | Meaning |
|------|---------|
| `/livez` | Process is up |
| `/readyz` | 503 if Postgres is down; 200 `degraded` if only Redis is down |

## Layout

```
app/
  api/          routes
  core/         settings, logging, middleware
  db/           engine, table definitions
  cache/        Redis client
  embeddings/   pinned model spec, ONNX encoder, embedding text
  matching/     skill vocabulary (skills.tsv) and extraction
  ingest/       cleaning, sampling, importing, job boards (ats.py), daily sync (sync.py)
config/         job_sources.toml: which company boards to sync
migrations/     Alembic (0001 pgvector, 0002 core tables, 0003 event tables, 0004 job sources)
scripts/        fetch_model.py, ingest.py, sync_jobs.py
tests/          unit (no services) and integration (Postgres, Redis, the model)
deploy/         Compose
docs/adr/       Architecture decision records
```
