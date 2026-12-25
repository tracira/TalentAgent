#!/usr/bin/env bash
# Daily on the app instance (a systemd timer): dump the database into the backup bucket.
# docs/runbooks/backup-restore.md says how to bring one back.
set -euo pipefail
export PATH="$PATH:/snap/bin" # the AWS CLI; a systemd service does not have it on its path

. /etc/talentagent.conf # AWS_REGION, BACKUP_BUCKET
stamp=$(date -u +%Y%m%dT%H%M%SZ)
docker compose -p talentagent exec -T postgres pg_dump -U talent -d talent -Fc |
  aws s3 cp --region "$AWS_REGION" - "s3://$BACKUP_BUCKET/db/$stamp.dump"
