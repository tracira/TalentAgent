"""How a notification leaves the system: through a Lambda function, or only into the log."""

import asyncio
import json
import logging
from typing import Any, Protocol

from app.events.schemas import Event

logger = logging.getLogger("app.notifier")

LAMBDA_TIMEOUT_S = 5


class NotifyError(Exception):
    pass


class Notifier(Protocol):
    async def send(self, event: Event) -> None: ...


class LogNotifier:
    """Used when no function is configured, so nothing is sent from a developer's machine."""

    async def send(self, event: Event) -> None:
        logger.info(
            "notification (not sent: TA_NOTIFY_LAMBDA is unset)",
            extra={"event_id": str(event.event_id)},
        )


class LambdaNotifier:
    def __init__(self, client: Any, function_name: str) -> None:
        self._client = client
        self._function_name = function_name

    async def send(self, event: Event) -> None:
        body = json.dumps(
            {
                "event_id": str(event.event_id),
                "candidate_id": str(event.payload.candidate_id),
                "job_id": event.payload.job_id,
                "application_id": str(event.payload.application_id),
            }
        )
        try:
            response = await asyncio.to_thread(
                self._client.invoke,
                FunctionName=self._function_name,
                InvocationType="RequestResponse",
                Payload=body.encode(),
            )
        except Exception as error:
            # Wrapped, so a slow Lambda is retried and dead-lettered like any other failure
            # (some botocore errors are OSErrors, which would read as "database down").
            raise NotifyError(f"invoke failed: {type(error).__name__}") from error
        # A function that raised still answers 200; only this field says so.
        if failure := response.get("FunctionError"):
            raise NotifyError(f"the function failed: {failure}")


def lambda_client() -> Any:
    import boto3
    from botocore.config import Config

    # One attempt: the consumer does the retrying.
    config = Config(
        connect_timeout=2,
        read_timeout=LAMBDA_TIMEOUT_S,
        retries={"total_max_attempts": 1, "mode": "standard"},
    )
    return boto3.client("lambda", config=config)
