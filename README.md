# TalentAgent

Semantic job matching engine.

**Status: M0 (project skeleton).** No matching, caching or events yet.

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

## Endpoints

| Path | Meaning |
|------|---------|
| `/livez` | Process is up |
| `/readyz` | 503 if Postgres is down; 200 `degraded` if only Redis is down |

## Layout

```
app/          FastAPI application (api, core, db, cache)
migrations/   Alembic
tests/        unit (no services) and integration (real Postgres and Redis)
deploy/       Compose
docs/adr/     Architecture decision records
```
