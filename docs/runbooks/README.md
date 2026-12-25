# Runbooks

For the Compose stack on one machine (`make stack`). Commands run from the repository root; `dc`
stands for:

```bash
alias dc='docker compose -f deploy/compose.yaml --env-file .env --profile app'
```

Prometheus is on <http://localhost:9090> (alerts under *Alerts*), Grafana on <http://localhost:3000>.

| Alert | Severity | Runbook |
|-------|----------|---------|
| `MatchLatencyHigh` | page | [latency](latency.md) |
| `ErrorRateHigh` | page | [errors](errors.md) |
| `OutboxBacklog` | page | [outbox backlog](outbox-backlog.md) |
| `ConsumerLagGrowing` | page | [consumer lag](consumer-lag.md) |
| `DeadLetters` | ticket | [dead letters](dead-letters.md) |
| `TargetDown` | page | [a process is down](target-down.md) |

Without an alert of their own: [Redis is down](redis-down.md), [Kafka is down](kafka-down.md),
[rolling back a release](rollback.md), [backup and restore](backup-restore.md),
[deploying to AWS and load-testing](deploy.md).

Alerts are only shown, not sent: there is no Alertmanager, and nobody is paged. `severity` says which
of them would be.
