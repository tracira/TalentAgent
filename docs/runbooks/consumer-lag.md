# A consumer is falling behind

`ConsumerLagGrowing`: a consumer group's lag has kept rising for 10 minutes. The alert names the
group: `analytics`, `notification` or `cache-invalidator`. Events are kept for 7 days.

## Look

1. `dc ps` and `dc logs --since 15m <service>` (the service of `cache-invalidator` is `invalidator`).
2. Warnings about the database or Redis: the consumer is waiting for it, on purpose.
3. `handling failed` lines: each such message is retried for about 6 s before it is dead-lettered.
4. `notification`: is the Lambda slow or failing?

## Fix

- A dependency: restore it; the consumer resumes where it left off.
- Too much for one process: each topic has 6 partitions, so up to 6 copies help:
  `dc up -d --scale analytics=3`. Prometheus scrapes by service name and will see only one of them;
  give it `dns_sd_configs` before running several for long.
- Messages that always fail: fix the cause, then see [dead letters](dead-letters.md).

## Confirm

The group's lag on the pipeline dashboard falls to zero.
