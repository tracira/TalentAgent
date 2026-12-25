# Kafka is down

The API keeps working. Changes are recorded in the outbox and published when the broker returns.
**Search events are dropped** once their small queue fills, by design. Notifications and analytics
are delayed, not lost. Job edits show up in match results only when cached entries expire (five
minutes at most); profile edits show at once.

## Fix

```bash
dc up -d kafka
```

The relay and consumers reconnect by themselves. `OutboxBacklog` clears as the backlog is sent.

## If the broker's data is lost

There is one broker with one copy. Events already marked published but not yet consumed are gone from
Kafka; they are still in `outbox` for 7 days. To publish everything since a time again (consumers
count each event once, so sending too much is safe):

```bash
dc exec postgres psql -U talent -d talent -c "update outbox set published_at = null where created_at > '2026-01-01 00:00+00'"
```

Put the time the data was last known good in the query. Missing topics are created when a worker
starts, so restart one first: `dc restart relay`.
