"""Sends the email for a submitted application, once per event (docs/adr/0005).

The consumer may invoke this again for one event: it crashed before recording `sent`, or the
invoke timed out. Powertools records each event_id in DynamoDB with a conditional write and
answers a repeat from that record without sending again.

One gap remains: if the function dies after SES accepted the mail and before the record is
completed, a retry sends it again. Email is not exactly-once.

Environment: IDEMPOTENCY_TABLE (partition key `id`, TTL attribute `expiration`), NOTIFY_FROM
and NOTIFY_TO (addresses verified in SES). Candidates have no contact address in this system,
so mail goes to one configured inbox.
"""

import os
import uuid
from typing import Any

import boto3
from aws_lambda_powertools.utilities.idempotency import (
    DynamoDBPersistenceLayer,
    IdempotencyConfig,
    idempotent,
)
from aws_lambda_powertools.utilities.typing import LambdaContext

SENDER = os.environ["NOTIFY_FROM"]
RECIPIENT = os.environ["NOTIFY_TO"]
# Longer than anything that could deliver the event again: Kafka retention and a DLQ replay.
KEEP_S = 30 * 24 * 3600

_ses = boto3.client("ses")


@idempotent(
    config=IdempotencyConfig(
        event_key_jmespath="event_id",
        raise_on_no_idempotency_key=True,  # the default would send without any protection
        expires_after_seconds=KEEP_S,
    ),
    persistence_store=DynamoDBPersistenceLayer(table_name=os.environ["IDEMPOTENCY_TABLE"]),
)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, str]:
    # Parsed, so that nothing but a number and a UUID can reach the mail.
    job_id, application_id = int(event["job_id"]), uuid.UUID(event["application_id"])
    text = f"Application {application_id} for job {job_id} was received."
    sent = _ses.send_email(
        Source=SENDER,
        Destination={"ToAddresses": [RECIPIENT]},
        Message={"Subject": {"Data": "Application received"}, "Body": {"Text": {"Data": text}}},
    )
    return {"message_id": sent["MessageId"]}
