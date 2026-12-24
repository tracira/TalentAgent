# M5 alert drill

`make drill`, 2026-12-24, commit 56fc810 with uncommitted changes, 32 minutes. The whole stack in Docker on one machine; each fault is real and then repaired.

| Alert | What was broken | Fired after | Cleared after the repair |
|---|---|---|---|
| `DeadLetters` | published an unreadable message | 15 s | not waited for |
| `TargetDown` | stopped the analytics consumer | 80 s | not waited for |
| `ConsumerLagGrowing` | kept publishing while it was stopped | 626 s | 30 s |
| `MatchLatencyHigh` | limited the API to 0.05 CPU under load | 330 s | 115 s |
| `ErrorRateHigh` | paused Postgres under load | 400 s | 130 s |
| `OutboxBacklog` | paused Kafka while jobs were edited | 110 s | 25 s |

Times include the `for:` period of the rule: they are how long a person would wait.
