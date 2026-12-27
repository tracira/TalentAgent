# Latency goal (G2)

200 requests a second for 10 minutes after a warm-up, cache off, random candidates.
Goal: p95 <= 45 ms, errors < 0.1%, nothing dropped.

| Setting | Value |
|---|---|
| commit | dd6c6e8 |
| date (UTC) | 2026-12-26 |
| app instance | m6i.xlarge |
| load generator | c6i.xlarge |
| availability zone | us-east-1a |
| API workers | 4 |
| open jobs | 19859 |
| jobs checksum (md5) | aaa7981b14bec4b127d9fe052dbebcff |
| candidates | 5000 |

| Run | Requests | p95 ms | p99 ms | Errors | Dropped |
|---|---|---|---|---|---|
| 1 | 120001 | 9.5 | 16.3 | 0.000% | 0 |
| 2 | 120000 | 9.6 | 17.8 | 0.000% | 0 |
| 3 | 120001 | 9.5 | 17.5 | 0.000% | 0 |

Median p95 9.5 ms. **Met.**
