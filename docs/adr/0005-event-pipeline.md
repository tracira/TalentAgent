# ADR 0005: Outbox, delivery and idempotency

- Status: accepted
- Date: 2026-12-23

## Context

Changes to jobs, profiles and applications have to reach analytics, a notification and the cache
(ADR 0004). Writing to Postgres and publishing to Kafka are two systems: done one after the other, a
crash between them either loses the event or announces a change that was rolled back. And any
consumer can die between doing its work and saying it did.

The goal (G4): nothing is counted twice, and nothing recorded through the outbox is lost.

## Decisions

**1. Transactional outbox.** The event is inserted into `outbox` in the transaction that makes the
change, after the row it is about, so it exists exactly when the change does. API writes, imports and
the daily sync all do this.

**2. A relay publishes; rows are marked only after the broker acknowledges.** `acks=all`, idempotent
producer. A crash after publishing and before marking publishes again. It picks rows by
`published_at IS NULL`, not by an id cursor, because a lower id can commit later. A transaction
advisory lock lets one relay work at a time, which keeps one key's events in order; a second process
is a standby with no failover to configure.

**3. At-least-once delivery, idempotent effects.** Offsets are committed after the work. Each consumer
makes repeats harmless in its own way:

| Consumer | A repeat is harmless because |
|---|---|
| analytics | the ledger rows `(group, event_id)` and the counters commit in one transaction |
| notification | the `notifications` row says `sent`; failing that, the Lambda's own record |
| cache-invalidator | bumping a version twice changes nothing anyone can see |

The ledger is kept 30 days, Kafka 7: a repeat can never arrive after its record is gone.

Analytics takes a whole poll into one transaction (since M6). Every search is an event, so a
transaction each was most of what a cache hit cost, and the consumer could not keep pace with the
throughput goal: after 20 s at full speed it needed another minute to catch up. If a batch fails for
a reason other than an outage, its messages are handled one by one, so one bad message still reaches
the dead-letter topic alone.

**4. Search events skip the outbox.** Writing a row per read would cost what the cache saves. They go
to a bounded in-memory queue and then straight to Kafka, and are dropped when Kafka is away. They are
counted once if they arrive, but not all of them need to.

**5. Retries, then a dead-letter topic; but an outage waits.** Five retries with doubling delays, then
`<topic>.<group>.dlq` with the reason and the source offset. An unreadable message goes there at
once. An unreachable database or Redis is neither: the consumer seeks back and waits, so an outage
does not drain the topic into the dead letters. `make dlq-replay` sends them back.

**6. Job changes are coalesced.** The invalidator bumps the corpus version at most once per 30 s, so
a bulk import does not hold the hit rate at zero. The first change does not wait; later ones are
applied at the end of the window, and their offsets are committed only then. Candidate changes are
not coalesced, and the API also bumps them directly after its commit, so people see their own edits
at once. The API does not bump for job changes (since M6): with a write a second, that emptied the
cache every second whatever the invalidator did.

**7. Email is at-least-once, and no more is claimed.** The Lambda records `event_id` in DynamoDB
(Powertools) before calling SES. If it dies after SES accepted the mail and before the record is
completed, a retry sends it again. Candidates have no contact address in this system, so the function
mails one configured inbox.

**8. Payloads carry ids only.** No profile text reaches the outbox, Kafka or a dead-letter topic. The
JSON Schema of the envelope is committed (`app/events/schema.v1.json`) and tested; changes must be
backward compatible.

## Alternatives

- **Publish from the request after committing.** Simpler, and loses events on a crash.
- **Kafka transactions for exactly-once.** They cover Kafka to Kafka. The effects here are a Postgres
  row, a Redis counter and an email, so the consumer has to be idempotent anyway.
- **Change data capture (Debezium).** No relay to write, but another service to run for one table.
- **Committing each message.** Simpler to reason about, a round trip per message; instead offsets are
  committed per poll, and a poll is cut short after 10 s so that slow retries never exceed Kafka's
  poll limit.

## Consequences

- G4 is checked by killing real processes at six points and counting
  ([report](../../loadtest/reports/m4-chaos.md)).
- One relay, one broker, one replica: a demonstration, not high availability. A broker whose disk is
  lost takes with it events already marked published.
- Events for one key can arrive out of order after a failed batch is published again. No consumer
  depends on order.
- With no relay running, the outbox grows until one is; nothing is lost.
- The notification path is tested against fakes of Lambda, DynamoDB and SES (moto). It has not been
  run on AWS; deployment is M6.
