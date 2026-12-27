import math
import random

import pytest

from app.matching.rerank import (
    Recalled,
    Weights,
    best_matches,
    collapse_roles,
    idf_weights,
    rerank,
    rrf_rerank,
    skill_overlap,
)

FLAT = Weights({}, 1.0)


def job(
    job_id: int,
    similarity: float,
    skills: tuple[int, ...] = (),
    *,
    title: str | None = None,
    company: str = "Acme",
    location: str | None = None,
) -> Recalled:
    return Recalled(
        job_id=job_id,
        external_id=f"test:{job_id}",
        title=title or f"Role {job_id}",
        company=company,
        location=location,
        remote=False,
        url=None,
        skill_ids=skills,
        similarity=similarity,
    )


def test_rare_skills_weigh_more() -> None:
    weights = idf_weights(100, {1: 90, 2: 3})

    assert weights[2] > weights[1] > 0
    assert weights[1] == pytest.approx(math.log(101 / 91) + 1)
    assert weights[999] == weights.default > weights[2]


def test_overlap_is_the_covered_share_of_the_jobs_skill_weight() -> None:
    weights = Weights({1: 1.0, 2: 3.0}, 1.0)

    assert skill_overlap({2}, (1, 2), weights) == pytest.approx(0.75)
    assert skill_overlap({1, 2, 7}, (1, 2), weights) == pytest.approx(1.0)
    assert skill_overlap({7}, (1, 2), weights) == 0.0


@pytest.mark.parametrize(("candidate", "job_skills"), [(set(), (1,)), ({1}, ())])
def test_overlap_is_unknown_when_either_side_has_no_skills(
    candidate: set[int], job_skills: tuple[int, ...]
) -> None:
    assert skill_overlap(candidate, job_skills, FLAT) is None


def test_score_blends_similarity_and_overlap() -> None:
    [result] = rerank([job(1, 0.8, (1, 2))], {1}, FLAT, alpha=0.6)

    assert result.score == pytest.approx(0.6 * 0.8 + 0.4 * 0.5)
    assert result.matched == (1,) and result.missing == (2,)


def test_a_job_without_skills_is_scored_on_similarity_alone() -> None:
    [result] = rerank([job(1, 0.8)], {1}, FLAT, alpha=0.6)

    assert result.score == pytest.approx(0.8)


def test_skill_overlap_can_reorder_and_alpha_one_ignores_it() -> None:
    jobs = [job(1, 0.80, (2,)), job(2, 0.75, (1,))]

    assert [r.job.job_id for r in rerank(jobs, {1}, FLAT, alpha=0.7)] == [2, 1]
    assert [r.job.job_id for r in rerank(jobs, {1}, FLAT, alpha=1.0)] == [1, 2]


def test_ties_are_broken_by_job_id() -> None:
    jobs = [job(3, 0.5), job(1, 0.5), job(2, 0.5)]

    assert [r.job.job_id for r in rerank(jobs, set(), FLAT, alpha=0.7)] == [1, 2, 3]


def test_rrf_favours_a_job_that_is_good_on_both_signals() -> None:
    jobs = [job(3, 0.9, (2,)), job(5, 0.8, (1,)), job(1, 0.1, (2,))]

    ranked = rrf_rerank(jobs, {1}, FLAT)

    # Job 5 is second on similarity and first on overlap; job 3 is first and last.
    assert [r.job.job_id for r in ranked] == [5, 3, 1]


def test_one_role_posted_in_several_cities_takes_one_place() -> None:
    jobs = [
        job(1, 0.9, title="Solutions Architect", location="Paris"),
        job(2, 0.8, title="solutions  architect", location="Berlin"),
        job(3, 0.7, title="Solutions Architect", location="Berlin"),
        job(4, 0.6, title="Solutions Architect", company="Other", location="Rome"),
    ]

    collapsed = collapse_roles(rerank(jobs, set(), FLAT, alpha=0.7))

    assert [r.job.job_id for r in collapsed] == [1, 4]
    assert collapsed[0].other_locations == ("Berlin",)


@pytest.mark.parametrize("seed", range(40))
def test_best_matches_is_the_head_of_the_collapsed_ranking(seed: int) -> None:
    draw = random.Random(seed)  # noqa: S311 - test data
    jobs = [
        job(
            job_id,
            draw.choice([0.5, 0.6, 0.7, draw.random()]),  # repeats, so that ties happen
            tuple(draw.sample(range(8), draw.randrange(4))),
            title=draw.choice(["Engineer", "engineer ", "Senior Engineer", "Intern", "Analyst"]),
            company=draw.choice(["Acme", "ACME", "Other"]),
            location=draw.choice(["Paris", "Berlin", "Rome", None]),
        )
        for job_id in draw.sample(range(1, 200), 40)
    ]
    have = set(draw.sample(range(8), draw.randrange(5)))
    weights = idf_weights(100, {skill: draw.randrange(1, 90) for skill in range(6)})
    level, limit = draw.choice([None, 0, 3]), draw.randrange(1, 15)

    expected = collapse_roles(rerank(jobs, have, weights, 0.9, level=level, beta=0.04))[:limit]

    assert best_matches(jobs, have, weights, 0.9, level=level, beta=0.04, limit=limit) == expected
