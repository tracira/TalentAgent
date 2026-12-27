from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.embeddings.spec import DEFAULT_MODEL_DIR

LOCAL_DATABASE_URL = "postgresql+asyncpg://talent:talent@localhost:5433/talent"


class Settings(BaseSettings):
    """Runtime configuration, read from TA_* environment variables and .env."""

    model_config = SettingsConfigDict(env_file=".env", env_prefix="TA_", extra="ignore")

    environment: Literal["local", "ci", "prod"] = "local"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    access_log_sample: float = Field(1.0, ge=0, le=1)  # see app/core/middleware.py

    database_url: str = LOCAL_DATABASE_URL
    db_pool_size: int = 10
    db_pool_timeout_s: float = 2.0
    db_statement_timeout_ms: int = 500

    redis_url: str = "redis://localhost:6380/0"
    # A busy event loop reads a reply late. At 50 ms that looked like a dead Redis under load,
    # the breaker opened and every request went to Postgres (docs/adr/0009).
    redis_timeout_ms: int = 500
    redis_connect_timeout_ms: int = 250

    readiness_timeout_s: float = 1.0

    # HS256 key for API tokens. No default: a secret committed to the repository would let
    # anyone mint tokens. Only the API needs it; `make secret` writes one to .env.
    jwt_secret: SecretStr | None = None
    jwt_issuer: str = "talentagent"
    jwt_audience: str = "talentagent-api"

    # Matching. alpha is chosen on the dev profiles only, see eval/reports/relevance.md.
    # score = alpha * similarity + (1 - alpha) * skill overlap. Close to 1 because cosine
    # similarity varies far less than the overlap between the jobs being reordered.
    match_alpha: float = Field(0.97, ge=0, le=1)
    # Taken off the score for each step between the candidate's level and the job's title.
    match_seniority_beta: float = Field(0.04, ge=0, le=1)
    match_recall_size: int = Field(100, ge=10, le=1000)
    # 200, not 100: Recall@100 at 20K jobs is 0.93 at 100 and 0.98 at 200 (loadtest/reports).
    hnsw_ef_search: int = Field(200, ge=10, le=1000)
    skill_stats_ttl_s: float = 300.0

    # Match results cached in Redis (docs/adr/0004). Off to measure the path without it.
    cache_enabled: bool = True
    cache_ttl_s: int = Field(300, ge=1, le=3600)  # the longest a result can be stale
    # After jobs change, a result computed less than this long ago is still served while it is
    # computed again, so a job change can take this long to show. 0 computes it first.
    cache_stale_s: float = Field(60.0, ge=0, le=3600)
    cache_prefix: str = "ta"  # namespace, so two databases can share one Redis

    # The event pipeline (docs/adr/0005). An empty bootstrap stops the API sending search
    # events; changes are still recorded in the outbox.
    kafka_bootstrap: str = "localhost:9094"
    kafka_topic_prefix: str = ""  # namespace, so two databases can share one broker
    kafka_session_timeout_ms: int = Field(10_000, ge=6_000, le=300_000)
    outbox_poll_s: float = Field(0.5, gt=0)
    invalidate_coalesce_s: float = Field(30.0, ge=0)  # job changes: at most one bump per window
    notify_lambda: str | None = None  # function name; unset, notifications are only logged
    worker_metrics_port: int | None = None

    model_dir: Path = DEFAULT_MODEL_DIR
    embed_concurrency: int = Field(2, ge=1, le=64)

    @model_validator(mode="after")
    def _reject_local_credentials_in_prod(self) -> "Settings":
        if self.environment == "prod" and self.database_url == LOCAL_DATABASE_URL:
            raise ValueError("TA_DATABASE_URL must be set when TA_ENVIRONMENT=prod")
        return self
