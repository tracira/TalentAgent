# Redis is down

Redis is only a cache. **Reads and writes keep working**, straight from Postgres, more slowly.
`readyz` answers `degraded` with status 200.

## What happens meanwhile

- A circuit breaker stops requests waiting on Redis; the cache dashboard counts them as `error`.
- The API remembers invalidations it could not apply and applies them when Redis returns.
- The invalidator does not commit job or profile events until it has applied them.

## Fix

```bash
dc up -d redis
```

Nothing else is needed. Watch the latency while it is away: the database takes the whole load, and
`MatchLatencyHigh` or `ErrorRateHigh` may follow.

If Redis came back **with old data** (a restored snapshot), version numbers may have gone backwards
and old results could be served. Restart it: it saves nothing, so it comes back empty
(`dc restart redis`).
