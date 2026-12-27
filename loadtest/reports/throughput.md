# Throughput goal (G3)

Highest rate with p95 < 100 ms, errors < 0.1% and nothing dropped, at it and at every
lower rate. Zipf-distributed candidates, about one job edit a second.
Goal: about 300 -> about 1200 requests a second with the cache.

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

Stale answers were computed before the latest job change and are not counted as hits.

| Cache | Run | Highest stable RPS | p95 ms there | Fresh hits there | Stale there |
|---|---|---|---|---|---|
| off | 1 | 300 | 29.1 | 0.0% | 0.0% |
| off | 2 | 300 | 27.7 | 0.0% | 0.0% |
| off | 3 | 300 | 63.8 | 0.0% | 0.0% |
| on | 1 | 1200 | 35.5 | 79.3% | 18.5% |
| on | 2 | 1200 | 37.5 | 81.4% | 16.2% |
| on | 3 | 1200 | 62.5 | 79.7% | 17.9% |

Medians over the runs:

| RPS | p95 ms, cache off | p95 ms, cache on | Fresh hits | Stale |
|---|---|---|---|---|
| 100 | 7.3 | 7.2 | 64.4% | 16.9% |
| 200 | 9.5 | - | - | - |
| 250 | 12.9 | - | - | - |
| 300 | 29.1 | - | - | - |
| 350 | 178.1 | - | - | - |
| 400 | 684.0 | - | - | - |
| 450 | 2040.1 | - | - | - |
| 900 | - | 22.0 | 82.4% | 13.3% |
| 1100 | - | 25.6 | 80.8% | 16.8% |
| 1200 | - | 37.5 | 79.7% | 17.9% |
| 1300 | - | 86.2 | 77.1% | 20.6% |
| 1400 | - | 153.8 | 75.8% | 21.7% |
| 1500 | - | 209.9 | 69.3% | 27.7% |

Cache off 300 RPS, cache on 1200 RPS: 4.0 times. **Met.**
