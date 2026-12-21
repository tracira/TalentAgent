from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.core.config import Settings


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
            "server_settings": {"statement_timeout": str(timeout_ms)},
        },
    )
