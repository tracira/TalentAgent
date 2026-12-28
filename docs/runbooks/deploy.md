# Deploy to AWS and load-test

Run against AWS on 2026-12-26: Terraform, `deploy.sh`, restoring the dataset, seeding and both k6
scripts. Not verified there: `backup.sh`, the rollback, the notification function and
`terraform destroy`. Correct this file as you go.

It costs money while the instances run: about $0.36 an hour for the two (us-east-1 on-demand list
prices, check them first). They stop themselves 8 hours after booting; a stopped instance still pays
for its disk. `terraform destroy` ends it.

## Before

- The code to be measured on `main` on GitHub: the instances clone it from there.
- An AWS account on the **paid plan** (the free plan does not offer these instance types) and
  credentials in your own shell (`aws sts get-caller-identity` answers). Do not put keys in the
  repository.
- A vCPU quota that fits both instances (8). New accounts may have less: Service Quotas, "Running
  On-Demand Standard instances".
- Terraform, the AWS CLI and its Session Manager plugin.

## Create

```bash
cp deploy/terraform/terraform.tfvars.example deploy/terraform/terraform.tfvars   # set budget_email
make lambda                               # only if notify_email is set
terraform -chdir=deploy/terraform init
terraform -chdir=deploy/terraform plan -out=apply.tfplan    # read it
terraform -chdir=deploy/terraform apply apply.tfplan
```

With `notify_email` set, follow the link SES mails to that address.

The instances install Docker and clone the repository on first boot (a few minutes;
`/var/log/cloud-init-output.log`). Get a shell with the `shell` output:

```bash
aws ssm start-session --region <region> --target <instance id>
```

## Start the app (on the app instance)

```bash
cd /opt/talentagent
sudo deploy/aws/deploy.sh main
curl -sk https://localhost/readyz     # fails: the certificate is for the private address
curl -s http://127.0.0.1:8000/readyz
```

Grafana and Prometheus listen on loopback only. Forward a port with the `grafana_tunnel` output.

## The job-search page (optional)

Store an Anthropic API key once, from your own machine. It is billed to your Console account and
must not pass through a chat, a file in the repository or Terraform:

```bash
read -rs KEY && aws ssm put-parameter --region us-east-1 --name /talentagent/anthropic-api-key --type SecureString --value "$KEY"; unset KEY
```

Deploy again. `deploy.sh` finds the key and starts the page on the instance's port 8080, loopback
only: it has no sign-in, so do not put it behind Caddy or open the port. Forward the port with the
AWS Session Manager plugin and open <http://localhost:8080>:

```bash
aws ssm start-session --region us-east-1 --target <app instance id> --document-name AWS-StartPortForwardingSession --parameters portNumber=8080,localPortNumber=8080
```

## Load the 20,000 jobs

On your machine (needs `make up` and the evaluation database of `make ingest` or
`scripts/evaluate.py`), build the dataset the benchmarks use and upload it:

```bash
uv run python -I scripts/bench.py setup
mkdir -p data/loadtest
docker compose -f deploy/compose.yaml exec -T postgres pg_dump -U talent -d talent_bench -Fc > data/loadtest/jobs20k.dump
aws s3 cp data/loadtest/jobs20k.dump s3://<bucket>/data/jobs20k.dump
```

On the app instance, restore it beside the empty database and switch, as in
[backup and restore](backup-restore.md), then seed the 5,000 candidates. Keep each `</dev/null`:
`exec -T` reads standard input, and would swallow the commands that follow it in a script or a paste.

```bash
dc() { sudo docker compose -p talentagent "$@"; }
aws s3 cp s3://<bucket>/data/jobs20k.dump /tmp/jobs20k.dump
dc exec -T postgres createdb -U talent talent_restore </dev/null
dc exec -T postgres pg_restore -U talent -d talent_restore --exit-on-error < /tmp/jobs20k.dump
dc stop api relay analytics notification invalidator
dc exec -T postgres psql -U talent -d postgres -c "alter database talent rename to talent_empty" -c "alter database talent_restore rename to talent" </dev/null
dc restart redis
sudo deploy/aws/deploy.sh main
export TA_JWT_SECRET=$(aws ssm get-parameter --region <region> --name /talentagent/jwt-secret --with-decryption --query Parameter.Value --output text)
python3 scripts/seed_candidates.py --url http://127.0.0.1:8000
sudo deploy/aws/describe.sh c6i.xlarge > /tmp/env.json
aws s3 cp /tmp/env.json s3://<bucket>/results/env.json
```

## Measure

The cache is set on the app instance; the runs are started on the load generator. Three runs of
each. On the load generator, first:

```bash
cd /opt/talentagent
export TA_JWT_SECRET=$(aws ssm get-parameter --region <region> --name /talentagent/jwt-secret --with-decryption --query Parameter.Value --output text)
```

| App instance | Load generator |
|---|---|
| `sudo TA_CACHE_ENABLED=false deploy/aws/deploy.sh main` | `for n in 1 2 3; do sudo --preserve-env=TA_JWT_SECRET loadtest/run.sh latency off $n; done` |
| (cache still off) | `for n in 1 2 3; do sudo --preserve-env=TA_JWT_SECRET loadtest/run.sh throughput off $n; done` |
| `sudo TA_CACHE_ENABLED=true deploy/aws/deploy.sh main` | `for n in 1 2 3; do sudo --preserve-env=TA_JWT_SECRET loadtest/run.sh throughput on $n; done` |

Seeding takes about six minutes. A latency run takes 12 minutes, a throughput run about 25. Watch CPU on the app instance
(`docker stats`) and on the load generator: a generator at its limit invalidates the run, and shows
as dropped iterations.

## Report

On your machine:

```bash
aws s3 cp --recursive s3://<bucket>/results loadtest/results
make loadreport
```

`loadtest/reports/latency.md` and `throughput.md` say whether the goals were met. If they were not,
tune one thing at a time and keep what each change did; if they still are not, the numbers that
were measured are the ones to quote.

## Afterwards

```bash
terraform -chdir=deploy/terraform destroy
```

It refuses to delete a backup bucket that is not empty. Look at what is in it and decide before
emptying it.
