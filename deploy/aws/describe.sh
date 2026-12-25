#!/usr/bin/env bash
# What the load-test reports record about a deployment. On the app instance:
#   sudo deploy/aws/describe.sh <load generator instance type> > env.json
set -euo pipefail
loadgen=${1:?usage: describe.sh <load generator instance type>}
cd /opt/talentagent

metadata() {
  local token
  token=$(curl -sf -X PUT http://169.254.169.254/latest/api/token \
    -H 'X-aws-ec2-metadata-token-ttl-seconds: 60')
  curl -sf -H "X-aws-ec2-metadata-token: $token" "http://169.254.169.254/latest/meta-data/$1"
}
sql() { docker compose -p talentagent exec -T postgres psql -U talent -d talent -Atc "$1"; }

api=$(docker compose -p talentagent ps -q api)
workers=$(docker inspect -f '{{join .Config.Cmd " "}}' "$api" | grep -oE 'workers [0-9]+' | cut -d' ' -f2)

python3 -I -c '
import json, sys
keys = ["commit", "date (UTC)", "app instance", "load generator", "availability zone",
        "API workers", "open jobs", "jobs checksum (md5)", "candidates"]
print(json.dumps(dict(zip(keys, sys.argv[1:], strict=True)), indent=2))
' "$(git rev-parse --short HEAD)" "$(date -u +%F)" "$(metadata instance-type)" "$loadgen" \
  "$(metadata placement/availability-zone)" "$workers" \
  "$(sql "select count(*) from jobs where status = 'open'")" \
  "$(sql "select md5(string_agg(id || ':' || content_hash, ',' order by id)) from jobs")" \
  "$(sql "select count(*) from candidates")"
