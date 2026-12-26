"""Stage two: reorder the recalled jobs by similarity and skill overlap.

    overlap = sum of idf(s) over skills in both  /  sum of idf(s) over the job's skills
    score   = alpha * similarity + (1 - alpha) * overlap - beta * seniority gap

Pure functions, no I/O, so the formula can be tested and evaluated on its own.
"""

import math
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace

from app.matching.seniority import job_level, seniority_gap

RRF_K = 60


@dataclass(frozen=True)
class Recalled:
    """A job returned by stage one."""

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
    total = sum(weights[skill] for skill in job_skills)
    covered = sum(weights[skill] for skill in job_skills if skill in candidate)
    return covered / total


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
    ranked = []
    for job in recalled:
        overlap = skill_overlap(candidate, job.skill_ids, weights)
        score = job.similarity
        if overlap is not None:
            score = alpha * job.similarity + (1 - alpha) * overlap
        score -= beta * seniority_gap(level, job_level(job.title))
        matched, missing = _split(candidate, job)
        ranked.append(Ranked(job, score, matched, missing))
    return sorted(ranked, key=lambda r: (-r.score, r.job.job_id))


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
    return job.company.casefold(), " ".join(job.title.casefold().split())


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
