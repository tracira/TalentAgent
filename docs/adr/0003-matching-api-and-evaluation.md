# ADR 0003: Matching API and offline evaluation

- Status: accepted
- Date: 2026-12-23

## Context

M2 adds the API on top of the job table: candidate profiles, matching, job writes, applications,
authentication and a way to tell whether the ranking is any good. The goal G1 is that semantic
matching beats keyword search: NDCG@10 on held-out profiles above the full-text baseline, with a
paired bootstrap 95% interval that does not cross zero. **G1 is not met** (decision 9).

*Update 2026-12-25: met on 60 new profiles once the ranking read job levels
([ADR 0008](0008-job-level-in-ranking.md)). LLM grades, so provisional.*

## Decisions

**1. Two stages, with a small weight for skills.** HNSW returns the 100 nearest open jobs; they are
reordered by `alpha * similarity + (1 - alpha) * overlap`, where overlap is the idf-weighted share of
the job's skills the candidate has. A job with no known skills keeps its similarity. `alpha` is 0.97:
cosine similarity varies about five times less than the overlap within one top 100 (standard
deviation 0.021 against 0.097), so the 0.5 to 0.9 range in the plan was all heavy reranking and all
worse than no reranking. On the dev profiles 0.97 is 0.007 above plain vector search; on the test
profiles it is 0.010 below. Neither difference is measurable. The formula stays because it explains
each result (matched and missing skills) and costs under 1 ms.

**2. The query is the profile with bge's instruction, without a "Skills:" line.** Chosen on dev
together with `alpha`. A unit test keeps the application's defaults equal to `eval/config.json`.

**3. One result per role.** Companies post a role once per city, so results are collapsed by
(company, title) and the other places are listed in `other_locations`. All systems in the evaluation
are collapsed the same way.

**4. Tokens are HS256 JWTs.** One service issues and verifies them, so a shared secret is enough.
There is no default secret: the API refuses to start without one of at least 32 characters. The
algorithm is fixed by the server, and `iss`, `aud` and `exp` are required. Asymmetric keys would be
needed once another service issues tokens.

**5. Someone else's candidate answers 404, also for admins.** A 403 would confirm that the id exists.
The `admin` role only allows writing job postings.

**6. Applications are idempotent in the database.** The unique constraints on
(candidate, idempotency key) and (candidate, job) decide the winner of concurrent retries, and the job
row is share-locked so it cannot close in between.

**7. Errors are RFC 9457 problems.** Validation errors say where and why but never echo the input,
which can be a resume. A busy or unreachable database answers 503 with `Retry-After`; other
unexpected errors answer 500. Both keep the request id.

**8. HNSW with `ef_search` 200.** Against an exact scan, Recall@100 at 19,859 jobs was 0.927 at
`ef_search` 100 and 0.979 at 200 (target 0.95), for about 0.3 ms. At 32 concurrent queries HNSW
served 756 queries a second with p95 56 ms, an exact scan 427 with p95 96 ms. At today's 2,837 jobs
the two are about equal, so the index is there for the size the latency goal is stated for. The
numbers are in `loadtest/reports/m2-local.md`.

**9. The evaluation, and its result.** 60 synthetic profiles, 30 to tune on and 30 to test. Results of
all systems are pooled, shuffled and graded 0 to 3 without showing which system returned them
(`eval/rubric.md`). On test, the served system scores 0.556 and the keyword baseline 0.473:
+0.083, interval [-0.012, +0.180]. It wins on 19 profiles and loses on 10, mostly non-engineering
ones (data centre programmes, brand design, sales development, communications). Plain vector search
has an interval just above zero (+0.093, [+0.002, +0.186]); switching to it after seeing test would
be choosing the system with the test set, so it does not count. At this spread, about 87 test
profiles would be needed to show a difference of this size four times in five.

The grades were given by an LLM. A person has not yet checked a sample (`evaluate.py spotcheck`), so
every number above is provisional.

**10. A CI gate on the dev profiles.** `eval/fixtures/` holds the vectors, skills and grades of the
graded dev jobs, without their text. CI fails if dev NDCG@10 drops more than 0.02.

**11. Skill idf is cached in process for five minutes.** Jobs change once a day. Redis caching of
results is M3 (ADR 0004).

## Consequences

- G1 stays open (closed later by ADR 0008). Candidates for the next attempt, to be tried on dev and confirmed on new profiles:
  fusing full-text and vector recall, a larger embedding model, and removing company boilerplate
  before embedding and skill extraction.
- The test set has been looked at. It was re-run once after `ef_search` changed (a recall decision);
  the verdict did not change. A new claim needs new profiles.
- The gate does not notice changes to how jobs are embedded, or to recall.
- There is no request body size limit until the reverse proxy (Caddy, M6), and `/metrics` must not
  be forwarded by it.
- The Docker image now contains the model. CI builds it, but the container has not been run.
