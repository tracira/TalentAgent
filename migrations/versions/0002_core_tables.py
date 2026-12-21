"""skills, jobs, candidates, applications

Revision ID: 0002
Revises: 0001
"""

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

# One statement per op.execute(): asyncpg cannot run several in one prepared statement.
UPGRADE = [
    """
    CREATE TABLE skills (
        id       integer PRIMARY KEY,
        name     text    NOT NULL UNIQUE,
        category text    NOT NULL,
        aliases  text[]  NOT NULL DEFAULT '{}'
    )
    """,
    """
    CREATE TABLE jobs (
        id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        external_id    text        NOT NULL UNIQUE,
        title          text        NOT NULL,
        company        text        NOT NULL,
        location       text,
        remote         boolean     NOT NULL DEFAULT false,
        description    text        NOT NULL,
        skill_ids      integer[]   NOT NULL DEFAULT '{}',
        status         text        NOT NULL DEFAULT 'open'
                       CHECK (status IN ('open', 'closed')),
        embedding      vector(384) NOT NULL,
        model_version  text        NOT NULL,
        skills_version text        NOT NULL,
        content_hash   bytea       NOT NULL,
        search         tsvector GENERATED ALWAYS AS
                       (to_tsvector('english', title || ' ' || description)) STORED,
        created_at     timestamptz NOT NULL DEFAULT now(),
        updated_at     timestamptz NOT NULL DEFAULT now()
    )
    """,
    # cosine ops: embeddings are L2-normalised and queried with <=>.
    """
    CREATE INDEX jobs_embedding_hnsw ON jobs
        USING hnsw (embedding vector_cosine_ops) WITH (m = 16, ef_construction = 64)
    """,
    "CREATE INDEX jobs_search_gin ON jobs USING gin (search)",
    """
    CREATE TABLE candidates (
        id              uuid        PRIMARY KEY,
        owner_sub       text        NOT NULL,
        profile_text    text        NOT NULL,
        skill_ids       integer[]   NOT NULL DEFAULT '{}',
        embedding       vector(384) NOT NULL,
        model_version   text        NOT NULL,
        skills_version  text        NOT NULL,
        content_hash    bytea       NOT NULL,
        profile_version bigint      NOT NULL DEFAULT 1,
        created_at      timestamptz NOT NULL DEFAULT now(),
        updated_at      timestamptz NOT NULL DEFAULT now()
    )
    """,
    "CREATE INDEX candidates_owner_sub_idx ON candidates (owner_sub)",
    """
    CREATE TABLE applications (
        id              uuid        PRIMARY KEY,
        candidate_id    uuid        NOT NULL REFERENCES candidates (id) ON DELETE CASCADE,
        job_id          bigint      NOT NULL REFERENCES jobs (id),
        idempotency_key text        NOT NULL,
        created_at      timestamptz NOT NULL DEFAULT now(),
        UNIQUE (candidate_id, job_id),
        UNIQUE (candidate_id, idempotency_key)
    )
    """,
    "CREATE INDEX applications_job_id_idx ON applications (job_id)",
]


def upgrade() -> None:
    for statement in UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    for table in ("applications", "candidates", "jobs", "skills"):
        op.execute(f"DROP TABLE {table}")
