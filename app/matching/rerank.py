"""Stage two: reorder the recalled jobs by similarity and skill overlap.

    overlap = sum of idf(s) over skills in both  /  sum of idf(s) over the job's skills
    score   = alpha * similarity + (1 - alpha) * overlap - beta * seniority gap

Pure functions, no I/O, so the formula can be tested and evaluated on its own.
"""

import math
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from functools import lru_cache
from typing import NamedTuple

from app.matching.seniority import job_level, seniority_gap

RRF_K = 60


class Recalled(NamedTuple):
    """A job returned by stage one. A tuple, because every match builds a hundred of them."""

    job_id: int
    external_id: str
    title: str
    company: str
    location: str | None
    remote: bool
    url: str | None
    skill_ids: tuple[int, ...]
    similarity: float


@dataclass(frozen=True)
class Ranked:
    job: Recalled
    score: float
    matched: tuple[int, ...]  # the job's skills the candidate has
    missing: tuple[int, ...]  # the job's skills the candidate lacks
    other_locations: tuple[str, ...] = ()  # the same role posted elsewhere


@dataclass(frozen=True)
class Weights:
    """idf per skill id. `default` covers a skill no open job had when it was computed."""

    by_skill: Mapping[int, float]
    default: float

    def __getitem__(self, skill_id: int) -> float:
        return self.by_skill.get(skill_id, self.default)


def idf_weights(open_jobs: int, jobs_per_skill: Mapping[int, int]) -> Weights:
    """Smoothed idf: rare skills count for more, and no weight is zero or negative."""

    def idf(jobs: int) -> float:
        return math.log((open_jobs + 1) / (jobs + 1)) + 1.0

    return Weights({skill: idf(count) for skill, count in jobs_per_skill.items()}, idf(0))


def skill_overlap(
    candidate: Collection[int], job_skills: Sequence[int], weights: Weights
) -> float | None:
    """Share of the job's skill weight the candidate covers; None when it cannot be judged.

    None, not zero, when either side has no known skills: the extractor finding nothing says
    nothing about the fit, and a zero would push those jobs down.
    """
    if not candidate or not job_skills:
        return None
    by_skill, default = weights.by_skill, weights.default
    of_job = [by_skill.get(skill, default) for skill in job_skills]
    covered = [w for skill, w in zip(job_skills, of_job, strict=True) if skill in candidate]
    return sum(covered) / sum(of_job)


def _split(candidate: Collection[int], job: Recalled) -> tuple[tuple[int, ...], tuple[int, ...]]:
    matched = tuple(s for s in job.skill_ids if s in candidate)
    missing = tuple(s for s in job.skill_ids if s not in candidate)
    return matched, missing


def rerank(
    recalled: Sequence[Recalled],
    candidate: Collection[int],
    weights: Weights,
    alpha: float,
    *,
    level: int | None = None,
    beta: float = 0.0,
) -> list[Ranked]:
    """Best first. Ties go to the lower job id, so the same input gives the same order.

    `level` is the candidate's (see seniority.py); None leaves levels out of the score.
    """
    ranked = [
        Ranked(job, _score(job, candidate, weights, alpha, level, beta), *_split(candidate, job))
        for job in recalled
    ]
    return sorted(ranked, key=lambda r: (-r.score, r.job.job_id))


def _score(
    job: Recalled,
    candidate: Collection[int],
    weights: Weights,
    alpha: float,
    level: int | None,
    beta: float,
) -> float:
    overlap = skill_overlap(candidate, job.skill_ids, weights)
    score = job.similarity
    if overlap is not None:
        score = alpha * job.similarity + (1 - alpha) * overlap
    return score - beta * seniority_gap(level, job_level(job.title))


def rrf_rerank(
    recalled: Sequence[Recalled], candidate: Collection[int], weights: Weights, k: int = RRF_K
) -> list[Ranked]:
    """Reciprocal rank fusion of the two signals. Compared with `rerank` in the evaluation."""
    by_similarity = sorted(recalled, key=lambda j: (-j.similarity, j.job_id))
    overlaps = {j.job_id: skill_overlap(candidate, j.skill_ids, weights) or 0.0 for j in recalled}
    by_overlap = sorted(recalled, key=lambda j: (-overlaps[j.job_id], j.job_id))
    scores: dict[int, float] = {}
    for ordering in (by_similarity, by_overlap):
        for rank, job in enumerate(ordering, start=1):
            scores[job.job_id] = scores.get(job.job_id, 0.0) + 1.0 / (k + rank)
    ranked = [Ranked(job, scores[job.job_id], *_split(candidate, job)) for job in recalled]
    return sorted(ranked, key=lambda r: (-r.score, r.job.job_id))


def role_key(job: Recalled) -> tuple[str, str]:
    return _role(job.company, job.title)


@lru_cache(maxsize=32_768)  # the same postings come back on every query
def _role(company: str, title: str) -> tuple[str, str]:
    return company.casefold(), " ".join(title.casefold().split())


def collapse_roles(ranked: Sequence[Ranked]) -> list[Ranked]:
    """One entry per (company, title): the best-ranked posting, with the other locations.

    Companies post one role once per city; without this a single role can fill the top ten.
    """
    best: dict[tuple[str, str], Ranked] = {}
    elsewhere: dict[tuple[str, str], list[str]] = {}
    for item in ranked:
        key = role_key(item.job)
        if key not in best:
            best[key] = item
            elsewhere[key] = []
            continue
        location = item.job.location
        if location and location != best[key].job.location and location not in elsewhere[key]:
            elsewhere[key].append(location)
    return [replace(item, other_locations=tuple(elsewhere[key])) for key, item in best.items()]


def best_matches(
    recalled: Sequence[Recalled],
    candidate: Collection[int],
    weights: Weights,
    alpha: float,
    *,
    level: int | None = None,
    beta: float = 0.0,
    limit: int,
) -> list[Ranked]:
    """`collapse_roles(rerank(...))[:limit]`, building only what is returned.

    The API keeps a handful of a hundred jobs, and building the rest cost more than scoring them.
    """
    scored = sorted(
        (-_score(job, candidate, weights, alpha, level, beta), job.job_id, job) for job in recalled
    )
    best: dict[tuple[str, str], tuple[Recalled, float, list[str]]] = {}
    for negated, _, job in scored:
        key = role_key(job)
        if (kept := best.get(key)) is None:
            best[key] = (job, -negated, [])
        elif job.location and job.location != kept[0].location and job.location not in kept[2]:
            kept[2].append(job.location)
    return [
        Ranked(job, score, *_split(candidate, job), tuple(elsewhere))
        for job, score, elsewhere in list(best.values())[:limit]
    ]
