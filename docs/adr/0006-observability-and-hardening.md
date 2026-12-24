# ADR 0006: Alerts, dashboards and hardening

- Status: accepted
- Date: 2026-12-23

## Context

The service now has a cache, a pipeline and several processes, any of which can fail without the API
noticing. M5 has to make a backlog or a burst of errors show itself, and keep known vulnerabilities
and secrets out of what is released. One machine, one person looking after it.

## Decisions

**1. Alert on what a user or the data would feel.** Slow matches, failing requests, events not being
published, a consumer falling behind, dead letters. Each rule has a runbook and a test that feeds it
series and says when it fires (`promtool test rules`).

**2. A sixth alert: a process cannot be scraped.** A dead process takes its metrics with it, so the
alerts about it go quiet exactly when they matter.

**3. Measure outside the thing that can hang.** The age of the oldest unpublished event is measured
by its own task in the relay. Measured after publishing, it froze when Kafka was away, which was the
one time it was needed.

**4. Dead letters are read from the topics,** through the Kafka exporter, not from a counter in the
consumer: a counter that restarts from zero can lose the one increment that mattered.

**5. Consumer lag alerts on growth,** as the plan has it: ten minutes of rising lag, not a large one.
A bulk import makes a large backlog that drains; a consumer that stops while nothing arrives is
caught by decision 2.

**6. Alerts are shown, not sent.** There is no Alertmanager: there is nowhere to send them yet, and no
on-call. Dashboards are provisioned from files, and Grafana is read-only with no login, reachable
from the machine only.

**7. Scans fail the build on what can be fixed.** `pip-audit` on the locked dependencies; Trivy on the
image (high and critical with a fix available) and on the repository for secrets. Scanner and
monitoring images are pinned by digest, and the scanner is given a copy of the image rather than the
Docker socket.

**8. The application holds nothing.** Non-root already; now also a read-only file system, no Linux
capabilities and no privilege escalation.

**9. A coverage floor of 80% on the parts that serve requests and handle events** (95% when set). It
stops erosion; it says nothing about whether the assertions are any good.

**10. The client times database calls too.** `statement_timeout` is enforced by the server, so it does
nothing when the server has stopped answering: with Postgres paused, ten requests (the pool size) got
no answer for over 90 seconds. The client now gives up two seconds after the server should have, and
all of them answer 503 within about five.

## Alternatives

- **A hosted monitoring service.** Less to run; an account, a bill and data leaving the machine.
- **Burn-rate alerts on an error budget.** Better at scale; needs an agreed SLO and real traffic.
- **A lag threshold.** Simpler, but it pages on every import.

## Consequences

- Nobody is woken. Before this serves anyone, add Alertmanager and a destination.
- `ConsumerLagGrowing` needs about twelve minutes to fire, and a flat backlog never fires it.
- Latency and error rules use short windows with `for: 5m`, so an outage is reported after five to
  seven minutes.
- Grafana's anonymous access and Prometheus without authentication are acceptable only on loopback;
  deployment (M6) must keep them off the internet.
- Checked by breaking a real stack ([drill report](../../loadtest/reports/m5-alerts.md)). The drill
  ran before decision 10; the paused database was measured again after it.
