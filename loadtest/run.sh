#!/usr/bin/env bash
# One load-test run, on the load generator (docs/runbooks/deploy.md):
#
#   TA_JWT_SECRET=... loadtest/run.sh <latency|throughput> <off|on> <run number>
#
# "off" or "on" says how the app's cache is set: change it there first (deploy.sh).
# RATES, DURATION, WARMUP, HOLD and JOBS are passed on to k6 when set. To rehearse on one
# machine, K6_NETWORK replaces the host network of the k6 container and K6_CPUSET keeps the
# generator off the cores the server is pinned to.
set -euo pipefail

K6_IMAGE=grafana/k6:2.4.0@sha256:d41bb79cd8de5a7ad619b53570e3712633e8bff0937010a5c6c57a4747e7a276

main() {
  local kind=${1:?usage: run.sh <latency|throughput> <off|on> <run number>}
  local cache=${2:?off or on} number=${3:?run number} status=0
  : "${TA_JWT_SECRET:?the secret of the deployed API}"
  [[ -f /etc/talentagent.conf ]] && . /etc/talentagent.conf
  export BASE_URL=${BASE_URL:-https://${APP_ADDRESS:?set BASE_URL}}

  cd "$(dirname "$0")"
  mkdir -p data results
  python3 ../scripts/seed_candidates.py --ids-only >data/candidates.json
  export CANDIDATES=/work/data/candidates.json OUT="/work/results/$kind-$cache-$number.json"
  # k6 exits non-zero when a threshold fails; the result is still a result.
  docker run --rm --network "${K6_NETWORK:-host}" ${K6_CPUSET:+--cpuset-cpus="$K6_CPUSET"} --user "$(id -u):$(id -g)" -v "$PWD:/work" -w /work \
    -e BASE_URL -e TA_JWT_SECRET -e CANDIDATES -e OUT \
    -e RATES -e DURATION -e WARMUP -e HOLD -e JOBS \
    "$K6_IMAGE" run "k6/$kind.js" || status=$?

  if [[ -n ${BACKUP_BUCKET:-} ]]; then
    aws s3 cp --region "$AWS_REGION" "results/$kind-$cache-$number.json" \
      "s3://$BACKUP_BUCKET/results/"
  fi
  return "$status"
}

main "$@"
