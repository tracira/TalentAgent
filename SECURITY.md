# Security policy

## Reporting a vulnerability

Please report it privately, through the contact links on <https://tracira.github.io>. Do not put the
details in a public issue.

Say what you did, what happened, and which commit you used. This is a personal project, so there is
no promised response time and no bounty.

## Supported versions

Only the latest commit on `main`.

## Intended, so not a vulnerability

- **The job-search page has no sign-in.** It acts as one user and spends that user's Claude credit,
  so it listens on loopback only. A way to reach it from another machine or another website *is* a
  vulnerability.
- **Grafana and Prometheus** listen on loopback only and are reached by port forwarding.
- **The local Compose stack** is for development. Do not expose it to a network.

## Checking dependencies

`make audit` looks for known vulnerabilities in the locked dependencies, and `make scan` runs Trivy
on the image and the repository.
