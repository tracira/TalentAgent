"""Clean, de-duplicate and sample a source down to the jobs we import."""

import hashlib
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field

from app.ingest.clean import CleanJob, RawJob, Rejection, clean_record, duplicate_key


@dataclass
class SelectionStats:
    rows_read: int = 0
    rejected: Counter[str] = field(default_factory=Counter)
    unique: int = 0
    selected: int = 0


def _rank(seed: int, external_id: str) -> tuple[int, str]:
    """Stable pseudo-random order: the same seed picks the same jobs whatever the file order."""
    digest = hashlib.sha256(f"{seed}:{external_id}".encode()).digest()
    return int.from_bytes(digest[:8], "big"), external_id


def select_jobs(
    read: Callable[[], Iterator[RawJob]], *, limit: int, seed: int
) -> tuple[list[CleanJob], SelectionStats]:
    """Two passes, so memory stays small however large the file is.

    Pass 1 cleans every row and remembers only a hash and a rank per unique posting.
    Pass 2 re-reads the file and keeps the `limit` postings with the best rank.
    """
    stats = SelectionStats()
    seen_ids: set[str] = set()
    best: dict[str, tuple[int, str]] = {}  # duplicate_key -> best rank

    for raw in read():
        stats.rows_read += 1
        if raw.external_id in seen_ids:
            stats.rejected["duplicate_id"] += 1
            continue
        seen_ids.add(raw.external_id)
        cleaned = clean_record(raw)
        if isinstance(cleaned, Rejection):
            stats.rejected[cleaned.value] += 1
            continue
        key, rank = duplicate_key(cleaned), _rank(seed, cleaned.external_id)
        if key in best:
            stats.rejected["duplicate_content"] += 1
            best[key] = min(best[key], rank)  # deterministic whichever copy came first
        else:
            best[key] = rank

    ranked = sorted(best.values())
    stats.unique = len(ranked)
    chosen = dict.fromkeys((external_id for _, external_id in ranked[:limit]))
    stats.selected = len(chosen)

    picked: list[CleanJob] = []
    emitted: set[str] = set()
    for raw in read():
        if raw.external_id not in chosen or raw.external_id in emitted:
            continue
        cleaned = clean_record(raw)
        if isinstance(cleaned, CleanJob):
            picked.append(cleaned)
            emitted.add(raw.external_id)
        if len(emitted) == len(chosen):
            break
    picked.sort(key=lambda job: _rank(seed, job.external_id))
    return picked, stats
