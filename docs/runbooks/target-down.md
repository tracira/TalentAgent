# A process is down

`TargetDown`: Prometheus has not been able to scrape a process for a minute. Its own metrics stop with
it, so the other alerts about it cannot fire.

| `job` | While it is down |
|-------|------------------|
| `api` | no requests are served |
| `relay` | events wait in the outbox; nothing downstream sees them |
| `analytics` | counts stop rising; the lag grows |
| `notification` | no notifications are sent; the lag grows |
| `invalidator` | the API still invalidates the cache itself, but the backstop is gone |
| `kafka` | consumer lag and dead letters are not watched |

## Fix

```bash
dc ps -a
```

`dc logs --since 30m <service>` shows why it stopped, then `dc up -d <service>`. Every process can be
killed at any point and restarted without losing or double-counting events
([G4](../../loadtest/reports/m4-chaos.md)).

## Confirm

The *Scrape targets up* panel shows 1 for every job.
