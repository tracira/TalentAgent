# ADR 0007: One instance, deployed with Terraform, load-tested from a second one

Status: accepted for the code; **not yet run on AWS**, so nothing here is proven there.

## Context

M6 puts the stack on AWS and measures the latency and throughput goals. It is a portfolio system
with no users: cost matters, and availability does not yet.

## Decisions

**1. The same Compose stack, on one `m6i.xlarge`.** `deploy/compose.prod.yaml` adds what production
needs: Caddy for TLS, four API workers, memory limits, log rotation, Postgres settings for 16 GB.
Not a burstable type: CPU credits would distort a load test.

**2. No SSH, only 443.** Shells and port forwarding go through SSM Session Manager. Without a domain
name, Caddy signs its own certificate, and clients are told to accept it.

**3. Build on the instance.** No registry: the instance clones the public repository and builds the
image once per commit, tagged with it. Rolling back is starting an earlier tag.

**4. Secrets in SSM Parameter Store,** written to a file in memory when the stack starts. Terraform
generates them, so they are also in its state file, which stays private and out of git.

**5. Load from a second instance in the same zone,** with k6 and a fixed arrival rate, so that a slow
server cannot slow the test down. The report script, not a person, decides whether a goal was met:
median of three runs, nothing dropped, and in the throughput test a rate counts only if every lower
rate passed too.

**6. Money is guarded three ways:** a budget that mails at half of $20 and at all of it, counting what
is used before credits; instances that stop themselves after eight hours; and `terraform destroy`.

**7. Job writes invalidate through the pipeline only.** Preparing the throughput test showed that
the API bumped the cache on every job write, so the 30 s coalescing of ADR 0005 never had an effect:
at one write a second the cache would have been emptied every second. Profile writes still
invalidate at once.

## Alternatives

- **ECS, RDS, ElastiCache, MSK.** The way this would grow. Several times the cost, and the goals are
  about the application, not managed services.
- **An image registry (ECR).** Worth it with more than one instance or a CI that deploys.
- **Load from a laptop.** Measures the home network.

## Consequences

- The instance is a single point of failure, with one copy of the database and of Kafka's log.
- `AmazonSSMManagedInstanceCore` lets an instance read any parameter of the account, not only its
  own. Acceptable in an account with nothing else in it.
- Containers can reach the instance role (hop limit 2). The role can invoke one function, read two
  secrets and use one bucket, besides what SSM needs.
- The first boot fetches packages, the source and the model from the internet.

## What the local rehearsal showed

Shortened runs on a laptop, the stack on four of its cores. They are not results, and another
machine will give other rates, but they show what to watch on AWS.

- Highest stable rate, same steps, before and after batching the analytics consumer and reading the
  cache in one round trip: **600 with the cache off both times; 1,200 then 1,600 with it on, so 2.0
  times then 2.7, short of the goal of four.** At 1,200 a second p95 went from 32 to 14 ms. A first
  run whose steps skipped 600 had said three times; it understated the uncached rate.
- CPU per request at saturation: a cache hit 1.81 to 0.90 ms, a miss 6.04 to 5.26 ms.
- A job write a second empties the cache every 30 s, and each time many requests miss at once.
  Merging over 60 s raised the hit rate from about 89% to 94% and cut p99 at 1,600 from 635 to
  113 ms, but 2,000 a second still failed, so the ratio did not move and the window stays 30 s.
- The failure at 2,000 was a collapse, and
  [ADR 0009](0009-serve-stale-while-refreshing.md) serves the old entry while computing the new one
  because of it. Whether that reaches four times is not measured: the laptop ran out of memory during
  the comparison.
- Past the uncached limit, requests waited two seconds
  for Postgres and were answered 503, which is the intended way to fail.
