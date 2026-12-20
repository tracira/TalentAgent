from typing import Literal

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

LOCAL_DATABASE_URL = "postgresql+asyncpg://talent:talent@localhost:5433/talent"


class Settings(BaseSettings):
    """Runtime configuration, read from TA_* environment variables and .env."""

    model_config = SettingsConfigDict(env_file=".env", env_prefix="TA_", extra="ignore")

    environment: Literal["local", "ci", "prod"] = "local"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    database_url: str = LOCAL_DATABASE_URL
    db_pool_size: int = 10
    db_pool_timeout_s: float = 2.0
    db_statement_timeout_ms: int = 500

    redis_url: str = "redis://localhost:6380/0"
    redis_timeout_ms: int = 50
    redis_connect_timeout_ms: int = 250

    readiness_timeout_s: float = 1.0

    @model_validator(mode="after")
    def _reject_local_credentials_in_prod(self) -> "Settings":
        if self.environment == "prod" and self.database_url == LOCAL_DATABASE_URL:
            raise ValueError("TA_DATABASE_URL must be set when TA_ENVIRONMENT=prod")
        return self
