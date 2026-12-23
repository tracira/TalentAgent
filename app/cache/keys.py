"""Cache key layout. Nothing here talks to Redis.

    <prefix>:ver:corpus                  bumped when jobs change
    <prefix>:ver:cand:<candidate>        bumped when that profile changes or is deleted
    <prefix>:match:v1:<ranker>:<candidate>:<cand_ver>:<corpus_ver>:<params>

A write does not delete cached results. It bumps a version, so the next read builds a new
key; the old entries are never asked for again and expire by TTL. Version keys have no TTL,
and Redis runs with volatile-lru, so memory pressure evicts results but never versions.
"""

import hashlib
import json
from uuid import UUID

# Bump when the response shape or the ranking code changes. Settings that change the ranking
# are part of `ranker_version` already.
CACHE_FORMAT = 1


def _digest(*parts: object) -> str:
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:16]


def ranker_version(*parts: object) -> str:
    """Names how results are produced, so a deploy that ranks differently starts cold."""
    return _digest(CACHE_FORMAT, *parts)


def params_hash(limit: int, remote: bool | None, location: str | None) -> str:
    # The location filter ignores case, so "Berlin" and "berlin" are one entry.
    return _digest(limit, remote, location.lower() if location else None)


def corpus_version_key(prefix: str) -> str:
    return f"{prefix}:ver:corpus"


def candidate_version_key(prefix: str, candidate_id: UUID) -> str:
    return f"{prefix}:ver:cand:{candidate_id}"


def match_key(
    prefix: str,
    ranker: str,
    candidate_id: UUID,
    candidate_version: int,
    corpus_version: int,
    params: str,
) -> str:
    return (
        f"{prefix}:match:v1:{ranker}:{candidate_id}:{candidate_version}:{corpus_version}:{params}"
    )
