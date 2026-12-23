"""Sync job postings from public company job boards (Greenhouse, Lever).

uv run python -I scripts/sync_jobs.py --config config/job_sources.toml
... --dry-run              fetch, clean and report; touches no database or model
... --only greenhouse:stripe   sync just this source (repeat the flag for several)
... --allow-mass-close     close jobs even if over half of a source's open jobs are gone

Exit code 0: every source synced. 1: a source failed, or the mass-close guard held back
a source. The other sources are synced either way.
"""

import argparse
import asyncio
import json
import logging
import re
import statistics
import sys
from dataclasses import asdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.cache.matches import bump_corpus_version  # noqa: E402
from app.core.config import Settings  # noqa: E402
from app.core.logging import configure_logging  # noqa: E402
from app.db.session import create_engine  # noqa: E402
from app.embeddings.encoder import OnnxEncoder  # noqa: E402
from app.ingest.ats import (  # noqa: E402
    FeedError,
    SourceSpec,
    fetch_source,
    load_sources,
    make_client,
)
from app.ingest.clean import RawJob  # noqa: E402
from app.ingest.sync import clean_feed, sync_sources  # noqa: E402
from app.matching.skills import Vocabulary  # noqa: E402

SYNC_STATEMENT_TIMEOUT_MS = 120_000  # HNSW maintenance makes batch inserts slower than queries
_LEFTOVER_MARKUP = re.compile(  # a tag or an entity that cleaning should have removed
    r"</?[a-zA-Z][a-zA-Z0-9]*(?:\s[^<>]*)?/?>|&(?:[a-zA-Z]+|#[0-9]+|#x[0-9a-fA-F]+);"
)


def describe(spec: SourceSpec, raw: list[RawJob], vocab: Vocabulary) -> dict[str, object]:
    jobs, rejected = clean_feed(spec.source, raw)
    per_job = [vocab.extract(f"{job.title}\n{job.description}") for job in jobs]
    return {
        "source": spec.source,
        "fetched": len(raw),
        "rejected": dict(rejected),
        "kept": len(jobs),
        "remote": sum(1 for job in jobs if job.remote),
        "with_url": sum(1 for job in jobs if job.url),
        "description_chars_median": int(statistics.median(len(j.description) for j in jobs))
        if jobs
        else 0,
        "descriptions_with_leftover_html": sum(
            1 for j in jobs if _LEFTOVER_MARKUP.search(j.description)
        ),
        "jobs_with_at_least_one_skill": round(sum(1 for ids in per_job if ids) / len(per_job), 3)
        if per_job
        else 0,
    }


async def run(args: argparse.Namespace) -> int:
    settings = Settings()
    configure_logging(settings.log_level)
    logging.getLogger("httpx").setLevel(logging.WARNING)  # it logs every request URL
    specs = load_sources(args.config)
    if args.only:
        unknown = sorted(set(args.only) - {spec.source for spec in specs})
        if unknown:
            print(f"not in {args.config.name}: {unknown}", file=sys.stderr)
            return 2
        specs = [spec for spec in specs if spec.source in args.only]
    vocab = Vocabulary.load()

    async with make_client() as client:

        async def fetch(spec: SourceSpec) -> list[RawJob]:
            return await fetch_source(client, spec)

        if args.dry_run:
            failed = 0
            for index, spec in enumerate(specs):
                if index:
                    await asyncio.sleep(1.0)
                try:
                    print(json.dumps(describe(spec, await fetch(spec), vocab)))
                except FeedError as exc:
                    failed += 1
                    print(json.dumps({"source": spec.source, "error": str(exc)}))
            return 1 if failed else 0

        encoder = OnnxEncoder()  # before any request: a missing model should fail first
        engine = create_engine(settings, statement_timeout_ms=SYNC_STATEMENT_TIMEOUT_MS)
        try:
            results = await sync_sources(
                engine,
                specs,
                fetch,
                encoder,
                vocab,
                max_close_fraction=1.0 if args.allow_mass_close else 0.5,
            )
        finally:
            await engine.dispose()
            # Even after a failure: some batches may have been committed.
            await bump_corpus_version(settings)

    print(json.dumps([asdict(result) for result in results], indent=2))
    return 0 if all(result.ok for result in results) else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--config", type=Path, default=Path("config/job_sources.toml"))
    parser.add_argument("--only", action="append", metavar="KIND:BOARD")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--allow-mass-close", action="store_true")
    return asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
