"""Tells the outside world about a submitted application, once.

Sending cannot be part of a database transaction, so this is at-least-once: the row says
`pending` before the call and `sent` after it. A crash in between calls the function again,
and the function's own idempotency record stops the second email.
"""

from sqlalchemy import text, update
from sqlalchemy.ext.asyncio import AsyncEngine

from app.db.models import Notification as Row
from app.events.faults import fault
from app.events.schemas import Event, EventType
from app.workers.notifier import Notifier

# Returns no row when there is nothing to do: already sent, or the candidate was deleted.
_CLAIM = text(
    "INSERT INTO notifications (event_id, candidate_id, status, attempts) "
    "SELECT :event_id, id, 'pending', 1 FROM candidates WHERE id = :candidate_id "
    "ON CONFLICT (event_id) DO UPDATE "
    "SET status = 'pending', attempts = notifications.attempts + 1, updated_at = now() "
    "WHERE notifications.status <> 'sent' "
    "RETURNING event_id"
)


class Notification:
    def __init__(self, engine: AsyncEngine, notifier: Notifier) -> None:
        self._engine = engine
        self._notifier = notifier

    async def handle(self, event: Event) -> None:
        if event.event_type is not EventType.APPLICATION_SUBMITTED:
            return
        values = {"event_id": event.event_id, "candidate_id": event.payload.candidate_id}
        async with self._engine.begin() as connection:
            if await connection.scalar(_CLAIM, values) is None:
                return
        await self._notifier.send(event)
        fault("notify.after_invoke")
        await self._set_status(event, "sent")

    async def give_up(self, event: Event) -> None:
        await self._set_status(event, "failed")

    async def _set_status(self, event: Event, status: str) -> None:
        statement = update(Row).where(Row.event_id == event.event_id)
        async with self._engine.begin() as connection:
            await connection.execute(statement.values(status=status))
