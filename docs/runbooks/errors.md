# Requests are failing

`ErrorRateHigh`: more than 1% of requests (health checks aside) have answered 5xx for 5 minutes.

## Look

1. API dashboard: which status? **503** is a dependency down or too slow; **500** is a bug.
2. `curl -s localhost:8000/readyz` names what is unreachable.
3. `dc logs --since 15m api | grep '"request failed"'`. Each line has a `request_id`, which the client
   also received in `x-request-id`.

## Fix

- 503 with Postgres failing readiness: `dc ps postgres`, `dc logs postgres`, `dc up -d postgres`.
  The API reconnects by itself.
- 503 while Postgres is healthy: the pool is exhausted or statements are timing out; see
  [latency](latency.md).
- 500: find the traceback in the log. If it began with a release, [roll back](rollback.md).

## Confirm

`readyz` says `ok` and the 5xx share returns to zero.
