#!/usr/bin/env bash
# Run on the app instance (deploy/terraform puts the repository in /opt/talentagent):
#
#   sudo deploy/aws/deploy.sh <git ref>               build that version once and start it
#   sudo deploy/aws/deploy.sh <git ref> --rollback    return to an image already built, without
#                                                     running migrations (docs/runbooks/rollback.md)
#
# TA_CACHE_ENABLED=false or TA_API_WORKERS=8 in front of it changes how the API runs.
set -euo pipefail

ENV_FILE=/run/talentagent/env # in memory only

parameter() {
  aws ssm get-parameter --region "$AWS_REGION" --name "/talentagent/$1" --with-decryption \
    --query Parameter.Value --output text
}

private_ip() {
  local token
  token=$(curl -sf -X PUT http://169.254.169.254/latest/api/token \
    -H 'X-aws-ec2-metadata-token-ttl-seconds: 60')
  curl -sf -H "X-aws-ec2-metadata-token: $token" http://169.254.169.254/latest/meta-data/local-ipv4
}

write_env() {
  local sha=$1 password secret address anthropic
  # Assigned one at a time, so that a failed lookup stops the script.
  password=$(parameter postgres-password)
  secret=$(parameter jwt-secret)
  address=$(private_ip)
  # Stored by hand, not by Terraform, so that the key is never in its state. Optional.
  anthropic=$(parameter anthropic-api-key 2>/dev/null) || anthropic=""
  install -d -m 0700 "$(dirname "$ENV_FILE")"
  (
    umask 077
    printf '%s\n' \
      "POSTGRES_PASSWORD=$password" \
      "TA_JWT_SECRET=$secret" \
      "TA_SITE_ADDRESS=$address" \
      "TA_NOTIFY_LAMBDA=$NOTIFY_LAMBDA" \
      "ANTHROPIC_API_KEY=$anthropic" \
      "AWS_DEFAULT_REGION=$AWS_REGION" \
      "IMAGE_TAG=$sha" \
      "TA_API_WORKERS=${TA_API_WORKERS:-4}" \
      "TA_CACHE_ENABLED=${TA_CACHE_ENABLED:-true}" >"$ENV_FILE"
  )
}

# A function, read whole before it runs: the checkout below may replace this very file.
main() {
  local ref=${1:?usage: deploy.sh <git ref> [--rollback]} mode=${2:-} sha
  . /etc/talentagent.conf # AWS_REGION, BACKUP_BUCKET, NOTIFY_LAMBDA
  cd /opt/talentagent

  git fetch --quiet --tags origin
  sha=$(git rev-parse --verify --quiet "origin/$ref^{commit}" || git rev-parse --verify "$ref^{commit}")
  git checkout --quiet --detach "$sha"
  write_env "$sha"

  local compose=(docker compose --env-file "$ENV_FILE"
    -f deploy/compose.yaml -f deploy/compose.prod.yaml --profile app)
  # The job-search page runs only when there is a key for it.
  local assistant=false
  if grep -q '^ANTHROPIC_API_KEY=.' "$ENV_FILE"; then
    assistant=true
    compose+=(--profile assistant)
  fi
  if [[ $mode == --rollback ]]; then
    docker image inspect "talentagent:$sha" >/dev/null
    "${compose[@]}" up -d --no-build --no-deps --wait api relay analytics notification invalidator
  else
    if ! docker image inspect "talentagent:$sha" >/dev/null 2>&1; then
      python3 scripts/fetch_model.py # the embedding model, checked by size and sha256
      "${compose[@]}" build migrate
    fi
    if $assistant && ! docker image inspect "talentagent-assistant:$sha" >/dev/null 2>&1; then
      python3 scripts/fetch_model.py
      "${compose[@]}" build assistant
    fi
    "${compose[@]}" up -d --wait
  fi
  echo "running $sha"
}

main "$@"
exit
