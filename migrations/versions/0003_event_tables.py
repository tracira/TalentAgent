"""outbox, processed_events, analytics_daily, notifications

Revision ID: 0003
Revises: 0002

The tables the event pipeline (M4) writes to. Created now so the whole schema
is reviewed and migrated together.
"""

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

UPGRADE = [
    """
    CREATE TABLE outbox (
        id           bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        event_id     uuid        NOT NULL UNIQUE,
        topic        text        NOT NULL,
        key          text        NOT NULL,
        payload      jsonb       NOT NULL,
        created_at   timestamptz NOT NULL DEFAULT now(),
        published_at timestamptz
    )
    """,
    # The relay only ever scans unpublished rows, so index only those.
    "CREATE INDEX outbox_unpublished_idx ON outbox (id) WHERE published_at IS NULL",
    # Idempotency ledger. Keep rows longer than the Kafka retention period.
    """
    CREATE TABLE processed_events (
        consumer_group text        NOT NULL,
        event_id       uuid        NOT NULL,
        processed_at   timestamptz NOT NULL DEFAULT now(),
        PRIMARY KEY (consumer_group, event_id)
    )
    """,
    "CREATE INDEX processed_events_processed_at_idx ON processed_events (processed_at)",
    # `day` comes from the event's occurred_at, never now(), so replays are deterministic.
    """
    CREATE TABLE analytics_daily (
        day        date    NOT NULL,
        event_type text    NOT NULL,
        job_id     bigint  NOT NULL DEFAULT 0,
        count      bigint  NOT NULL DEFAULT 0,
        PRIMARY KEY (day, event_type, job_id)
    )
    """,
    """
    CREATE TABLE notifications (
        event_id     uuid        PRIMARY KEY,
        candidate_id uuid        NOT NULL REFERENCES candidates (id) ON DELETE CASCADE,
        status       text        NOT NULL CHECK (status IN ('pending', 'sent', 'failed')),
        attempts     integer     NOT NULL DEFAULT 0,
        updated_at   timestamptz NOT NULL DEFAULT now()
    )
    """,
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for table in ("notifications", "analytics_daily", "processed_events", "outbox"):
        op.execute(f"DROP TABLE {table}")
