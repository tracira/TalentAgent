# Events are not being published

`OutboxBacklog`: the oldest unpublished event is more than a minute old. **Nothing is lost**: events
wait in Postgres until they can be sent, and the API keeps working.

## Look

1. `dc ps relay kafka` and `dc logs --since 15m relay`.
2. How much is waiting:
   `dc exec postgres psql -U talent -d talent -c "select count(*), min(created_at) from outbox where published_at is null"`

## Fix

- Kafka is down or unreachable: [Kafka is down](kafka-down.md).
- The relay is stopped or stuck: `dc restart relay`. A second relay is harmless: only one publishes at
  a time.
- Do **not** delete rows from `outbox` or set `published_at` by hand: those events would never be sent.

## Confirm

The age on the pipeline dashboard drops to 0. Consumer lag rises while the backlog arrives, then
falls.
