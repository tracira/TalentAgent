"""Cache key layout. Nothing here talks to Redis.

    <prefix>:ver:corpus                  bumped when jobs change
    <prefix>:ver:cand:<candidate>        bumped when that profile changes or is deleted
    <prefix>:match:v2:<ranker>:<candidate>:<cand_ver>:<params>

A write does not delete cached results. A candidate write bumps a version that is part of the
key, so the next read builds a new key and the old entry expires by TTL. A job write bumps the
corpus version, which entries carry inside them (app/cache/matches.py). Version keys have no
TTL, and Redis runs with volatile-lru, so memory pressure evicts results but never versions.
"""

import hashlib
import json
from uuid import UUID

# Bump when the response shape or the ranking code changes. Settings that change the ranking
# are part of `ranker_version` already.
CACHE_FORMAT = 2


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
    prefix: str, ranker: str, candidate_id: UUID, candidate_version: int, params: str
) -> str:
    head, tail = match_key_ends(prefix, ranker, candidate_id, params)
    return f"{head}{candidate_version}{tail}"


def match_key_ends(prefix: str, ranker: str, candidate_id: UUID, params: str) -> tuple[str, str]:
    """A match key without the candidate's version, which only Redis knows."""
    return f"{prefix}:match:v2:{ranker}:{candidate_id}:", f":{params}"
