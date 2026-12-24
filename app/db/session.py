from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.core.config import Settings

# How much longer than the server's statement_timeout the client waits for an answer.
CLIENT_GRACE_S = 2


def create_engine(settings: Settings, *, statement_timeout_ms: int | None = None) -> AsyncEngine:
    """The API uses the configured timeout; batch jobs pass a longer one."""
    timeout_ms = statement_timeout_ms or settings.db_statement_timeout_ms
    return create_async_engine(
        settings.database_url,
        pool_size=settings.db_pool_size,
        max_overflow=0,
        pool_timeout=settings.db_pool_timeout_s,
        pool_pre_ping=True,
        # Keeps bound values (resume text, later) out of exception messages and logs.
        hide_parameters=True,
        connect_args={
            "timeout": 2,
            # For a server that has stopped answering, which cannot enforce its own timeout.
            "command_timeout": timeout_ms / 1000 + CLIENT_GRACE_S,
            "server_settings": {"statement_timeout": str(timeout_ms)},
        },
    )
