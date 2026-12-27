"""The text that gets embedded.

Changing the job side means bumping TEMPLATE_VERSION (spec.py); changing the candidate side
means bumping PROFILE_TEMPLATE_VERSION here, so stored vectors are recomputed.
"""

import re
from collections.abc import Sequence

_REQUIREMENTS_HEADER = re.compile(
    r"^[ \t]*(?:requirements|required qualifications|basic qualifications|"
    r"minimum qualifications|qualifications|required skills|"
    r"what you(?:'|’)ll need|what we(?:'|’)re looking for|who you are)"
    r"[ \t]*:?[ \t]*$",
    re.IGNORECASE | re.MULTILINE,
)
# A short line that ends with ":" or is ALL CAPS starts the next section.
_ANY_HEADER = re.compile(
    r"^[ \t]*(?:[A-Z][A-Za-z &/'’-]{2,60}:|[A-Z][A-Z &/'’-]{3,60})[ \t]*$", re.MULTILINE
)
_MAX_SECTION_CHARS = 1500

PROFILE_TEMPLATE_VERSION = "p1"
# bge models are trained to see this in front of a query that searches longer passages.
QUERY_INSTRUCTION = "Represent this sentence for searching relevant passages: "
# Titles the model reads poorly in short: a profile of just "sde" matched almost at random.
_SHORTHANDS = {
    "sde": "software development engineer",
    "swe": "software engineer",
    "mle": "machine learning engineer",
    "fde": "forward deployed engineer",
}
_SHORTHAND = re.compile(rf"(?<![\w-])({'|'.join(_SHORTHANDS)})(?![\w-])", re.IGNORECASE)


def prioritize_requirements(description: str) -> str:
    """Move the requirements section to the front.

    The model reads at most 512 tokens, and the part of a posting that says what
    the job needs often comes after the company pitch.
    """
    header = _REQUIREMENTS_HEADER.search(description)
    if header is None:
        return description
    following = _ANY_HEADER.search(description, header.end())
    stop = min(
        following.start() if following else len(description),
        header.end() + _MAX_SECTION_CHARS,
    )
    section = description[header.start() : stop].strip()
    rest = (description[: header.start()] + description[stop:]).strip()
    return f"{section}\n\n{rest}" if rest else section


def build_embedding_text(title: str, skill_names: Sequence[str], description: str) -> str:
    parts = [title.strip()]
    if skill_names:
        parts.append("Skills: " + ", ".join(skill_names))
    parts.append(prioritize_requirements(description))
    return "\n".join(parts)


def spell_out(profile: str) -> str:
    """The profile with the full title after each shorthand; otherwise unchanged."""
    return _SHORTHAND.sub(lambda m: f"{m[0]} ({_SHORTHANDS[m[0].lower()]})", profile)


def build_profile_text(
    profile: str,
    skill_names: Sequence[str],
    *,
    instruction: bool = True,
    skills_line: bool = False,
) -> str:
    """The candidate side: the query that is compared with job vectors.

    The two switches exist for the evaluation; the defaults are what the dev profiles chose.
    """
    parts = []
    if skills_line and skill_names:
        parts.append("Skills: " + ", ".join(skill_names))
    parts.append(spell_out(profile).strip())
    text = "\n".join(parts)
    return QUERY_INSTRUCTION + text if instruction else text
