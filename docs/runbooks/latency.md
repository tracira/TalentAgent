# Match latency is high

`MatchLatencyHigh`: the p95 of `GET /v1/candidates/{id}/matches` has been over 100 ms for 5 minutes.

## Look

1. **Cache dashboard, hit ratio.** A fall means more requests are doing the full search. Causes: Redis
   unreachable (see [Redis is down](redis-down.md)), or jobs changing constantly.
2. **Cache dashboard, p95 by stage.** Says whether the time goes into recall, rerank or elsewhere.
3. **API dashboard, database connections.** At the pool limit (10 per API process), requests queue.
4. `docker stats`: is Postgres or the API out of CPU? A sync or an import running now?

## Fix

- Redis: bring it back.
- An import or sync is running: wait, or stop it. It commits in batches and can be run again.
- The database is slow: `dc exec postgres psql -U talent -d talent -c "select pid, now() - query_start as age, left(query, 80) from pg_stat_activity where state = 'active' order by age desc"`.
  Queries are cut off after 500 ms by `TA_DB_STATEMENT_TIMEOUT_MS`; if the database does not answer
  at all, the client gives up two seconds after that.
- Plain load: run more API processes. With more than one Uvicorn worker, set
  `PROMETHEUS_MULTIPROC_DIR` first, or the metrics will be wrong.

## Confirm

The p95 panel is back under 100 ms; the alert clears within a few minutes.
