# ADR 0009: Serve a stale match result while computing it again

- Status: accepted
- Date: 2026-12-25
- Changes [ADR 0004](0004-versioned-match-cache.md), decision 1

## Context

A job change bumps the corpus version, at most once per 30 s, and with ADR 0004's keys that empties
the cache for every candidate at once. At 2,000 requests a second on four cores this did not end in
a slow moment but in a collapse that did not recover: recomputations filled the CPU, Redis calls
passed their 50 ms timeout, the circuit breaker switched the cache off, every request went to
Postgres, and requests failed waiting for a database connection.

## Decisions

**1. The corpus version moves from the key into the entry.** An entry records the corpus version it
was computed from and when the computation started. The candidate's version stays in the key.

**2. A stale entry is served for 60 s from its computation.** The response says `X-Cache: stale`.
The age counts from before the database was read, so a response never misses a job change that is
older than `TA_CACHE_STALE_S`, provided the invalidator has bumped the version by then. Zero turns
this off.

**3. One computation replaces it behind the response, a few at a time.** Each process refreshes at
most two entries at once, and a Redis lock keeps two processes off the same one. A read that finds
both slots busy is answered stale and a later read asks again, so popular entries come first and
recomputation cannot take over the connection pool.

**4. Only job changes are served stale.** A change to one's own profile still changes the key, and
is visible on the next read.

**Also changed: Caddy's memory limit, 256 MB to 512 MB.** It spent a 2,000 RPS test at the limit,
with the kernel reclaiming its memory all the while.

**Changed later: the Redis timeout, 50 ms to 500 ms.** On AWS (m6i.xlarge), with stale entries
served, the same collapse came back at 1,000 requests a second: the timeouts fired because the
event loop was too busy to read replies, not because Redis was slow. With 500 ms the same step
passed. The price is that a Redis that hangs delays up to five requests per process by half a
second before the breaker opens.

## Consequences

- A job change is visible within 60 s, not 30 s, while the pipeline is up. This is the price. A
  closed job can be listed for up to that long; applying to it is still refused.
- The first reader of a candidate after a change sees the old result; the next one the new.
- One entry per candidate and query is kept, where there was one per corpus version.
- A cold cache (a deploy that changes the ranking, a restarted Redis) has nothing stale to serve and
  is as exposed as before. The collapse described above can still be reached that way: the breaker
  cannot tell a slow Redis from a busy event loop.

## Measurements

All on a laptop with the stack on four of its cores, so they compare builds and say nothing about
AWS.

- At 2,000 requests a second, same image, one run each: with stale answers off it collapsed (about
  700 answered a second, p95 over 2 s, no recovery); with them on it held 2,000, with one overload of
  about 18 s that it recovered from.
- Three rounds against the build without these changes are **inconclusive**. The host ran out of
  memory as they went (swap 12.7 to 19.1 GB), and the new build's highest stable rate with the cache
  on was 1,600, then nothing, then nothing. In the first round the old build failed every step from
  800 up and the new one passed 800 to 1,600, and 2,400 and 2,800 with p95 at most 21 ms; 2,000
  failed on dropped requests alone. That is one run, not a result.
- The collapse can still happen. In the last run 19,490 requests failed waiting for a database
  connection, alongside 1,759 Redis timeouts: while the breaker is open every request goes to
  Postgres. Serving stale answers removes one way into that state and adds no way out of it.

## Alternatives

- **A longer invalidation window.** Makes the collapse rarer and each job change later, and leaves it
  in place.
- **Turning requests away when too many are computing.** Those requests still count as failures, so
  it would not raise the rate that meets the goal. It would help the service recover, and is not done
  yet.
- **Computing every candidate's matches ahead of time.** Most of them are never asked for.
