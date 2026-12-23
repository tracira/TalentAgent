"""Import job postings.

uv run python -I scripts/ingest.py kaggle-linkedin --path data/kaggle-linkedin/postings.csv
... --dry-run     clean, de-duplicate, sample and report; touches no database or model
"""

import argparse
import asyncio
import json
import statistics
import sys
from collections import Counter
from dataclasses import asdict
from functools import partial
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.cache.matches import bump_corpus_version  # noqa: E402
from app.core.config import Settings  # noqa: E402
from app.core.logging import configure_logging  # noqa: E402
from app.db.session import create_engine  # noqa: E402
from app.embeddings.encoder import OnnxEncoder  # noqa: E402
from app.ingest.clean import CleanJob  # noqa: E402
from app.ingest.pipeline import ingest_jobs  # noqa: E402
from app.ingest.select import SelectionStats, select_jobs  # noqa: E402
from app.ingest.sources import read_kaggle_linkedin  # noqa: E402
from app.matching.skills import Vocabulary  # noqa: E402

IMPORT_STATEMENT_TIMEOUT_MS = (
    120_000  # HNSW maintenance makes batch inserts slower than API queries
)


def describe(stats: SelectionStats, jobs: list[CleanJob], vocab: Vocabulary) -> dict[str, object]:
    per_job = [vocab.extract(f"{job.title}\n{job.description}") for job in jobs]
    counts = Counter(skill_id for ids in per_job for skill_id in ids)
    lengths = [len(job.description) for job in jobs]
    return {
        "rows_read": stats.rows_read,
        "rejected": dict(stats.rejected),
        "unique_after_cleaning": stats.unique,
        "selected": stats.selected,
        "description_chars_median": int(statistics.median(lengths)) if lengths else 0,
        "jobs_with_at_least_one_skill": (
            round(sum(1 for ids in per_job if ids) / len(per_job), 3) if per_job else 0
        ),
        "skills_per_job_mean": round(statistics.fmean(len(ids) for ids in per_job), 2)
        if per_job
        else 0,
        "top_skills": [(vocab.names([i])[0], n) for i, n in counts.most_common(15)],
    }


async def run(args: argparse.Namespace) -> int:
    settings = Settings()
    configure_logging(settings.log_level)
    vocab = Vocabulary.load()

    jobs, stats = select_jobs(
        partial(read_kaggle_linkedin, args.path), limit=args.limit, seed=args.seed
    )
    print(json.dumps(describe(stats, jobs, vocab), indent=2))
    if args.dry_run:
        return 0

    engine = create_engine(settings, statement_timeout_ms=IMPORT_STATEMENT_TIMEOUT_MS)
    try:
        report = await ingest_jobs(engine, jobs, OnnxEncoder(), vocab, batch_size=args.batch_size)
    finally:
        await engine.dispose()
        await bump_corpus_version(settings)  # even after a failure: batches commit one by one
    print(json.dumps(asdict(report), indent=2))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    sub = parser.add_subparsers(dest="source", required=True)
    kaggle = sub.add_parser("kaggle-linkedin", help="arshkon/linkedin-job-postings, postings.csv")
    kaggle.add_argument("--path", type=Path, required=True)
    kaggle.add_argument("--limit", type=int, default=20_000)
    kaggle.add_argument("--seed", type=int, default=42)
    kaggle.add_argument("--batch-size", type=int, default=128)
    kaggle.add_argument("--dry-run", action="store_true")
    return asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
