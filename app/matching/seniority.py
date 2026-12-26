"""How far a job's level is from the candidate's, read from the profile text and the job title.

Similarity says what a job is about and little about its level: a master's student and a
staff engineer can describe the same work. The ranking takes `beta * gap` off a job's score.
Both readings are rules of thumb, and where the text says nothing they stay out of the way.
"""

import re
from functools import lru_cache

# Part of the cache key (app/cache/keys.py): bump it when the rules below change.
RULES_VERSION = "s1"

ENTRY, EARLY, MID, SENIOR, STAFF, DIRECTOR = range(6)

_STUDENT = re.compile(r"\b(?:student|graduating|new[- ]grad(?:uate)?)\b", re.IGNORECASE)
_YEARS = re.compile(r"\b(\d{1,2})\s*\+?\s*years?\b", re.IGNORECASE)

# The first pattern that matches a title decides its level.
_TITLES = tuple(
    (level, re.compile(pattern, re.IGNORECASE))
    for level, pattern in (
        (ENTRY, r"\b(?:intern|internship|new[- ]grad(?:uate)?|early career|junior|graduate)\b"),
        (DIRECTOR, r"\b(?:director|head of|vp|vice president)\b"),
        # "Member of Technical Staff" and "Chief of Staff" name no level, and a
        # "Staff Accountant" is a junior one.
        (STAFF, r"\b(?:(?<!technical )(?<!of )staff(?! accountant)|principal|lead(?! gen))\b"),
        (SENIOR, r"\b(?:senior|sr)\b"),
        (EARLY, r"\bassociate\b"),
    )
)


def candidate_level(profile: str) -> int | None:
    """None when the profile does not say: then no job is marked down for its level."""
    longest = max((int(years) for years in _YEARS.findall(profile)), default=None)
    if _STUDENT.search(profile) and (longest is None or longest < 2):
        return ENTRY
    if longest is None:
        return None
    if longest <= 1:
        return EARLY
    if longest <= 4:
        return MID
    return SENIOR if longest <= 8 else STAFF


@lru_cache(maxsize=8192)  # the same titles come back on every query
def job_level(title: str) -> int | None:
    """None for a title that states no level."""
    return next((level for level, pattern in _TITLES if pattern.search(title)), None)


def seniority_gap(candidate: int | None, job: int | None) -> int:
    """Steps between the two levels; 0 is a fit."""
    if candidate is None:
        return 0
    if job is None:  # no level in the title: open to anyone, but rarely to a student
        return 2 if candidate == ENTRY else 0
    if job == ENTRY and candidate != ENTRY:
        return candidate + 1  # internships and new-graduate roles are not for the experienced
    return abs(job - candidate)
