import asyncio
import gc
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api import applications, candidates, health, jobs, metrics
from app.cache.client import create_redis
from app.cache.keys import ranker_version
from app.cache.matches import MatchCache
from app.core.config import Settings
from app.core.logging import configure_logging
from app.core.metrics import track_pool
from app.core.middleware import RequestContextMiddleware
from app.core.problems import install_problem_handlers
from app.core.security import require_secret
from app.db.session import create_engine
from app.embeddings.encoder import Encoder, OnnxEncoder
from app.events.search import SearchEvents
from app.matching.retrieval import JobCards
from app.matching.seniority import RULES_VERSION
from app.matching.skills import Vocabulary
from app.matching.stats import SkillStats


def create_app(settings: Settings | None = None, *, encoder: Encoder | None = None) -> FastAPI:
    """`encoder` replaces the ONNX model in tests."""
    settings = settings or Settings()
    require_secret(settings)  # fail at start-up, not on the first request
    configure_logging(settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.encoder = encoder or OnnxEncoder(settings.model_dir)
        app.state.engine = create_engine(settings)
        track_pool(app.state.engine)
        app.state.redis = create_redis(settings)
        app.state.match_cache = MatchCache(
            app.state.redis,
            ranker=ranker_version(
                app.state.encoder.model_version,
                app.state.vocab.version,
                settings.match_alpha,
                settings.match_seniority_beta,
                RULES_VERSION,
                settings.match_recall_size,
                settings.hnsw_ef_search,
            ),
            prefix=settings.cache_prefix,
            ttl_s=settings.cache_ttl_s,
            stale_s=settings.cache_stale_s,
            enabled=settings.cache_enabled,
        )
        app.state.search_events = SearchEvents(settings) if settings.kafka_bootstrap else None
        if app.state.search_events is not None:
            app.state.search_events.start()
        # What start-up built (modules, the model) lives as long as the process. Frozen, the
        # collector stops walking it on every full collection.
        gc.collect()
        gc.freeze()
        try:
            yield
        finally:
            gc.unfreeze()
            if app.state.search_events is not None:
                await app.state.search_events.stop()
            await app.state.match_cache.drain()
            await app.state.redis.aclose()
            await app.state.engine.dispose()

    app = FastAPI(title="TalentAgent", version="0.4.0", lifespan=lifespan)
    app.state.settings = settings
    app.state.vocab = Vocabulary.load()
    app.state.skill_stats = SkillStats(settings.skill_stats_ttl_s)
    app.state.job_cards = JobCards()
    app.state.embed_slots = asyncio.Semaphore(settings.embed_concurrency)
    app.add_middleware(RequestContextMiddleware, sample=settings.access_log_sample)
    install_problem_handlers(app)
    for module in (health, metrics, candidates, jobs, applications):
        app.include_router(module.router)
    return app
