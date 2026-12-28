# Changelog

No version has been tagged yet, so changes are listed by the day they landed on `main`. The
milestone walkthroughs (in Chinese) are in [`docs/`](docs/).

## 2026-12-28

- The job-search page has a new layout: a start screen, matches as a table, chat below.
- The page can run on a deployed instance, on loopback only.
- README rewritten; MIT license added.
- Fixed: partitions with no committed offset no longer cancel out real consumer lag.

## 2026-12-26

- M7: a local job-search page with a Claude agent that asks before it writes.
- Stale matches are served while they are refreshed; ranking reads the job level; analytics events
  are handled in batches.
- Fixed location and role matching; the load-test goals are met on AWS.

## 2026-12-25

- M6: AWS deployment with Terraform, and load-test tooling.

## 2026-12-24

- M4: transactional outbox, Kafka and idempotent consumers.
- M5: metrics, dashboards, alerts, runbooks and hardening.

## 2026-12-23

- M2: the matching API and its relevance evaluation.
- M3: a versioned match cache in Redis.

## 2026-12-21

- M1: the data layer and a daily sync from public job boards, with a macOS schedule.

## 2026-12-19

- M0: project skeleton.
