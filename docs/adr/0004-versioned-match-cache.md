# ADR 0004: Versioned cache for match results

- Status: accepted; decision 1 changed by [ADR 0009](0009-serve-stale-while-refreshing.md)
- Date: 2026-12-23

## Context

A match request costs about 10 ms at 20K jobs, mostly the vector search, and the same candidate
reads the same page again and again. Caching the answer is cheap. Showing someone an answer that
ignores the change they just made is the thing to avoid.

## Decisions

**1. Read-through, with versions in the key.** The response JSON is stored under
`match:v1:<ranker>:<candidate>:<candidate version>:<corpus version>:<query>`. A write deletes
nothing; it increments the candidate's version or the corpus version, so the next read asks for a
new key. `ranker` is a hash of the model, vocabulary and ranking settings, so a deploy that ranks
differently starts cold.

**2. Versions are read before the database.** A read that overlaps a write may compute the old
result, but files it under the old version, which nobody asks for again. This holds only while reads
and writes go to one Postgres server; a read replica would need a new design.

**3. The version is bumped after the commit.** For a candidate, by the request that wrote: every
successful `PUT` or `DELETE` bumps, even one that changed nothing, so retrying a write whose answer
was lost repairs the cache; the invalidator of ADR 0005 is the backstop. For jobs, by the
invalidator only, at most once per 30 s (changed in M6: the API used to bump on every job write,
which made the coalescing useless). The sync and import scripts bump the corpus version after each
run.

**4. A bump that fails is kept and retried.** If Redis is unreachable during a write, the process
remembers the bump and performs it before it next reads the cache. Without this, entries from before
an outage would be served after it. Two cases are not covered until M4: the process exits before
Redis returns, or other processes can reach Redis while this one cannot. Both are bounded by the TTL.

**5. The entry names its owner.** It is answered only to a token with that subject; anyone else
falls through to Postgres, which answers 404. A hit therefore needs no database query, which is most
of what makes it cheap.

**6. One computation per key.** Inside a process, concurrent misses share one task. Across
processes, the first takes a Redis lock (`SET NX PX 2000`); the others poll for its result for up to
200 ms and then compute it themselves.

**7. Redis failing is never the request failing.** 500 ms timeout (50 ms at first: see ADR 0009), no retries, and after 5 failures in
a row a circuit breaker skips Redis, trying again every 5 s. Readiness reports `degraded`, not down.

**8. TTL 300 s, ±10%.** The bound on every kind of staleness, and the jitter keeps entries written
together from expiring together.

**9. Redis keeps nothing on disk.** `volatile-lru` evicts results, which have a TTL, and never the
version keys, which have none. With snapshots on, a restart could restore old versions and the
results filed under them.

## Measurements

One machine, 19,859 jobs, one worker ([details](../../loadtest/reports/m3-cache.md)):

| | miss | hit |
|---|---|---|
| p50, one request at a time | 10.2 ms | 2.0 ms |
| most requests a second, one worker | 385 | 2,256 |

A hit costs about 0.17 of a miss, so by arithmetic the 4× throughput goal (G3) needs a hit rate of
at least 90%. No mixed traffic has been measured; that is M6, with a separate load generator.

Since M6 the versions and the entry are read by one Lua script, in one round trip instead of two:
about a tenth less CPU on a hit. The script names a key it was not given, which a single Redis
allows and a Redis Cluster would not.

## Consequences

- A change to one's own profile is visible on the next read. A job change is visible within 60 s
  while the pipeline is up (30 s before ADR 0009), and at the latest when the entry expires (five
  minutes).
- A job change makes every entry stale, but no more often than every 30 s.
- Without the workers (`make run` alone) job changes wait for the entry to expire.
- A job can stay listed after it closed if the bump was lost. Applying to it is still refused.
- Writing to the database by hand does not invalidate anything.
- A deleted profile's cached results (job list and skill names, not the profile text) become
  unreachable at once and expire within five and a half minutes.
- The scheduled sync runs an installed copy of the code: `make schedule-on` again, or it will not
  bump the version. It also starts only Postgres, so with Redis down the bump is lost; a restarted
  Redis is empty.
