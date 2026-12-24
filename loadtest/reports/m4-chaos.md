# M4 fault matrix (G4)

`make chaos ROUNDS=20 EVENTS=10000`, 2026-12-24, on the code committed with this report.
Darwin arm64; Postgres, Redis and Kafka in Docker on the same machine; Lambda, DynamoDB and SES faked in process by moto.

| Crash | Rounds | Injected | Counted | Delivered again | Mean time |
|---|---|---|---|---|---|
| C1: consumer dies with a message in hand, before handling it | 20 | 200,000 | 200,000 | 1,198 | 39 s |
| C2: consumer dies before the database commit | 20 | 200,000 | 200,000 | 1,139 | 40 s |
| C3: consumer dies after the database commit, before the offset commit | 20 | 200,000 | 200,000 | 1,003 | 42 s |
| C4: relay dies after publishing, before marking the rows | 20 | 200,000 | 200,000 | 2,000 | 33 s |
| C5: consumer dies after the Lambda call, before recording `sent` | 20 | 2,000 | 2,000 | 20 | 8 s |
| C6: one of three consumers is killed, then replaced | 20 | 200,000 | 200,000 | not measured | 21 s |

**120 runs, 1,002,000 unique events injected, 1,002,000 counted: nothing counted twice, nothing lost.**

- *Injected* is unique events put in the outbox; *counted* is the sum of the `analytics_daily` counters. For C5 both are emails: applications submitted, and emails SES accepted.
- *Delivered again* is what the pipeline had to recognise and drop. For C1 to C3 it is what had been counted when the process died but whose offset had not been committed: offsets are committed once per poll, so it includes earlier messages of the same poll.
- C5 uses 100 applications a round, because each one calls the function.
- Search events do not go through the outbox and are not part of this matrix. A test publishes them twice and checks that they are counted once.
- A run fails if anything lands in a dead-letter topic.
