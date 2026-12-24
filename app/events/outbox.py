"""Record events in the caller's transaction: they exist exactly when the change commits.

Call after writing the row the event is about. The row lock then makes two changes to one
thing take their outbox ids in commit order.
"""

from collections.abc import Sequence

from sqlalchemy import insert
from sqlalchemy.ext.asyncio import AsyncConnection

from app.db.models import Outbox
from app.events.schemas import Event


async def add(connection: AsyncConnection, events: Sequence[Event]) -> None:
    if not events:
        return
    rows = [
        {
            "event_id": event.event_id,
            "topic": event.topic,
            "key": event.key,
            "payload": event.model_dump(mode="json"),
        }
        for event in events
    ]
    await connection.execute(insert(Outbox), rows)
