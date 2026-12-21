"""jobs: source, url, closed_at

Revision ID: 0004
Revises: 0003

A job feed (Greenhouse, Lever) lists what is open today. A job that disappears from the
feed is closed, which needs to know which feed a row came from (`source`) and when it was
closed (`closed_at`; NULL for a job that was never closed by a sync). `url` is the page a
candidate applies on.
"""

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

# One statement per op.execute(): asyncpg cannot run several in one prepared statement.
UPGRADE = [
    "ALTER TABLE jobs ADD COLUMN source text",
    # external_id is "<source>:<id>", and <source> may itself contain a colon
    # ("greenhouse:anthropic:123"), so the source is everything before the last colon.
    r"UPDATE jobs SET source = regexp_replace(external_id, ':[^:]*$', '')",
    "ALTER TABLE jobs ALTER COLUMN source SET NOT NULL",
    "ALTER TABLE jobs ADD COLUMN url text",
    "ALTER TABLE jobs ADD COLUMN closed_at timestamptz",
    # The sync asks "which jobs of this source are open?" once per source per run.
    "CREATE INDEX jobs_source_status_idx ON jobs (source, status)",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    op.execute("DROP INDEX jobs_source_status_idx")
    for column in ("closed_at", "url", "source"):
        op.execute(f"ALTER TABLE jobs DROP COLUMN {column}")  # noqa: S608 - fixed names
