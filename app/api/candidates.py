"""Candidate profiles and the match endpoint.

Every route checks that the candidate belongs to the token's subject. Someone else's id
answers 404, the same as an id that does not exist.
"""

import hashlib
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response
from pydantic import AfterValidator
from starlette.datastructures import State

from app.api.deps import off_loop
from app.api.schemas import (
    MatchesOut,
    MatchOut,
    ProfileIn,
    ProfileOut,
    storable,
)
from app.cache.keys import params_hash
from app.core.metrics import stage
from app.core.problems import ProblemError
from app.core.security import CurrentPrincipal, Principal
from app.db import repositories as repo
from app.db.repositories import AnyRow
from app.embeddings.encoder import Encoder
from app.embeddings.text import PROFILE_TEMPLATE_VERSION, build_profile_text, spell_out
from app.events import outbox
from app.events.schemas import EventType, new_event
from app.matching.rerank import Ranked, best_matches
from app.matching.retrieval import Filters, recall
from app.matching.seniority import candidate_level
from app.matching.skills import Vocabulary

router = APIRouter(prefix="/v1/candidates", tags=["candidates"])

MAX_LIMIT = 50


def _owned(candidate: AnyRow | None, principal: Principal) -> AnyRow:
    if candidate is None or candidate.owner_sub != principal.sub:
        raise ProblemError(404, "No such candidate.")
    return candidate


def embed_profile(encoder: Encoder, vocab: Vocabulary, profile: str) -> tuple[list[int], Any]:
    skill_ids = vocab.extract(profile)
    vector = encoder.encode([build_profile_text(profile, vocab.names(skill_ids))])[0]
    return skill_ids, vector


def profile_hash(profile: str) -> bytes:
    """Of what is embedded: a profile whose spelled-out form changes is embedded again."""
    return hashlib.sha256(f"{PROFILE_TEMPLATE_VERSION}\x1f{spell_out(profile)}".encode()).digest()


@router.put("/{candidate_id}/profile")
async def put_profile(
    candidate_id: UUID,
    body: ProfileIn,
    principal: CurrentPrincipal,
    request: Request,
    response: Response,
) -> ProfileOut:
    """Create or replace a profile. The vector is computed now, so matching only reads it."""
    state = request.app.state
    vocab: Vocabulary = state.vocab
    encoder: Encoder = state.encoder
    digest = profile_hash(body.profile_text)

    async with state.engine.connect() as connection:
        existing = await repo.get_candidate(connection, candidate_id)
    if existing is not None:
        _owned(existing, principal)
        if (
            bytes(existing.content_hash) == digest
            and existing.model_version == encoder.model_version
            and existing.skills_version == vocab.version
        ):
            # Still bumped: repeating a PUT whose first answer was lost must refresh reads.
            await state.match_cache.invalidate_candidate(candidate_id)
            return ProfileOut(
                candidate_id=candidate_id,
                profile_version=existing.profile_version,
                skills=vocab.names(existing.skill_ids),
                changed=False,
            )

    # No connection is held while the model runs.
    skill_ids, vector = await off_loop(request, embed_profile, encoder, vocab, body.profile_text)
    async with state.engine.begin() as connection:
        version = await repo.upsert_candidate(
            connection,
            {
                "id": candidate_id,
                "owner_sub": principal.sub,
                "profile_text": body.profile_text,
                "skill_ids": skill_ids,
                "embedding": vector,
                "model_version": encoder.model_version,
                "skills_version": vocab.version,
                "content_hash": digest,
            },
        )
        if version is not None:
            changed = new_event(EventType.CANDIDATE_UPDATED, candidate_id=candidate_id)
            await outbox.add(connection, [changed])
    if version is None:
        raise ProblemError(404, "No such candidate.")
    await state.match_cache.invalidate_candidate(candidate_id)  # after the commit
    response.status_code = 201 if version == 1 else 200
    return ProfileOut(
        candidate_id=candidate_id,
        profile_version=version,
        skills=vocab.names(skill_ids),
        changed=True,
    )


@router.get("/{candidate_id}/matches", response_model=MatchesOut)
async def get_matches(
    candidate_id: UUID,
    principal: CurrentPrincipal,
    request: Request,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = 10,
    remote: bool | None = None,
    location: Annotated[
        str | None, Query(min_length=1, max_length=200), AfterValidator(storable)
    ] = None,
) -> Response:
    """The best open jobs. Answered from Redis when nothing has changed since last time."""
    state = request.app.state
    filters = Filters(remote=remote, location=location)

    async def compute() -> bytes:
        matches = await _rank(state, candidate_id, principal, limit, filters)
        with stage("serialize"):
            return matches.model_dump_json().encode()

    result = await state.match_cache.get(
        candidate_id, principal.sub, params_hash(limit, remote, location), compute
    )
    if state.search_events is not None:  # cache hits are searches too
        state.search_events.record(candidate_id)
    return Response(result.body, media_type="application/json", headers={"X-Cache": result.status})


async def _rank(
    state: State, candidate_id: UUID, principal: Principal, limit: int, filters: Filters
) -> MatchesOut:
    settings = state.settings
    vocab: Vocabulary = state.vocab

    async with state.engine.connect() as connection, connection.begin():
        with stage("load_candidate"):
            candidate = _owned(await repo.get_candidate(connection, candidate_id), principal)
        if candidate.model_version != state.encoder.model_version:
            raise ProblemError(
                409, "The profile was stored with an older model. PUT the profile again."
            )
        with stage("recall"):
            recalled = await recall(
                connection,
                candidate.embedding,
                candidate.model_version,
                limit=settings.match_recall_size,
                ef_search=settings.hnsw_ef_search,
                filters=filters,
                cards=state.job_cards,
            )
        weights = await state.skill_stats.weights(connection)

    with stage("rerank"):
        top = best_matches(
            recalled,
            set(candidate.skill_ids),
            weights,
            settings.match_alpha,
            level=candidate_level(candidate.profile_text),
            beta=settings.match_seniority_beta,
            limit=limit,
        )
    return MatchesOut(
        candidate_id=candidate_id,
        profile_version=candidate.profile_version,
        matches=[_match(item, vocab) for item in top],
    )


def _match(item: Ranked, vocab: Vocabulary) -> MatchOut:
    job = item.job
    return MatchOut(
        job_id=job.job_id,
        title=job.title,
        company=job.company,
        location=job.location,
        other_locations=list(item.other_locations),
        remote=job.remote,
        url=job.url,
        score=round(item.score, 6),
        similarity=round(job.similarity, 6),
        matched_skills=vocab.names(item.matched),
        missing_skills=vocab.names(item.missing),
    )


@router.delete("/{candidate_id}", status_code=204)
async def delete_candidate(
    candidate_id: UUID, principal: CurrentPrincipal, request: Request
) -> None:
    """Erases the profile text, its vector and the candidate's applications."""
    async with request.app.state.engine.begin() as connection:
        deleted = await repo.delete_candidate(connection, candidate_id, principal.sub)
        if deleted:
            gone = new_event(EventType.CANDIDATE_DELETED, candidate_id=candidate_id)
            await outbox.add(connection, [gone])
    if not deleted:
        raise ProblemError(404, "No such candidate.")
    await request.app.state.match_cache.invalidate_candidate(candidate_id)
