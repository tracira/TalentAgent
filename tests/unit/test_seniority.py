import pytest

from app.matching.rerank import Recalled, Weights, rerank
from app.matching.seniority import candidate_level, job_level, seniority_gap


@pytest.mark.parametrize(
    ("profile", "level"),
    [
        ("Master's student graduating in 2027. Interned as a backend developer.", 0),
        ("New grad looking for a first role.", 0),
        ("Developer with 1 year of experience.", 1),
        ("Data analyst, 3 years of SQL.", 2),
        ("Backend engineer with 5 years in payments.", 3),
        ("Engineering leader, 12+ years; the last 3 years managing.", 4),
        # A past of studying does not make an experienced person a student.
        ("PhD student for a while, then 6 years in industry.", 3),
        ("Engineer with 8 years who has mentored students.", 3),
        # Nothing said, nothing assumed.
        ("I have been building backend systems since 2015.", None),
        ("Designed a 4-year roadmap.", None),
    ],
)
def test_the_candidates_level_comes_from_what_the_profile_says(
    profile: str, level: int | None
) -> None:
    assert candidate_level(profile) == level


@pytest.mark.parametrize(
    ("title", "level"),
    [
        ("Software Engineer Intern", 0),
        ("Software Engineer, New Grad", 0),
        ("Associate Product Manager", 1),
        ("Senior Software Engineer", 3),
        ("Sr. Solutions Engineer", 3),
        ("Staff+ Software Engineer, Inference", 4),
        ("Senior Staff Engineer", 4),
        ("Tech Lead, Payments", 4),
        ("Senior Director, Sales", 5),
        ("Head of Data", 5),
        ("Associate Director of Finance", 5),
        ("Software Engineer", None),
        ("Engineering Manager, Internal Tools", None),
        ("Member of Technical Staff", None),
        ("Chief of Staff", None),
        ("Staff Accountant", None),
        ("Lead Generation Specialist", None),
    ],
)
def test_the_jobs_level_comes_from_its_title(title: str, level: int | None) -> None:
    assert job_level(title) == level


@pytest.mark.parametrize(
    ("candidate", "job", "gap"),
    [
        (None, 4, 0),  # the profile says nothing: no job is marked down
        (3, None, 0),  # a title with no level is open to the experienced
        (0, None, 2),  # but rarely to a student
        (0, 0, 0),
        (0, 3, 3),
        (3, 3, 0),
        (3, 4, 1),
        (3, 0, 4),  # an internship is further off than its number
    ],
)
def test_the_gap_between_levels(candidate: int | None, job: int | None, gap: int) -> None:
    assert seniority_gap(candidate, job) == gap


def _posting(job_id: int, title: str, similarity: float) -> Recalled:
    return Recalled(job_id, str(job_id), title, "Acme", None, False, None, (), similarity)


def test_a_level_mismatch_moves_a_slightly_closer_job_down() -> None:
    recalled = [_posting(1, "Staff Engineer", 0.80), _posting(2, "Software Engineer", 0.77)]
    weights = Weights({}, 1.0)

    ignoring = rerank(recalled, set(), weights, 0.97)
    reading = rerank(recalled, set(), weights, 0.97, level=2, beta=0.04)

    assert [r.job.job_id for r in ignoring] == [1, 2]
    assert [r.job.job_id for r in reading] == [2, 1]
    assert reading[1].score == pytest.approx(0.80 - 2 * 0.04)
