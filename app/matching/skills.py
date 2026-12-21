"""Skill vocabulary and extraction.

The vocabulary is skills.tsv, with permanent ids. Extraction is Aho-Corasick over
the lower-cased text, then boundary and context checks so short or common words
("Go", "R", "Excel") do not match in ordinary prose.
"""

import hashlib
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

import ahocorasick

VOCAB_PATH = Path(__file__).with_name("skills.tsv")
# Bump when the matching rules change, so stored skill_ids are recomputed.
MATCHER_VERSION = "m1"

_WORD_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789_")
_LEFT_PUNCT = frozenset(",/;(|•·:")
_RIGHT_PUNCT = frozenset(",/;)|•·")
_WORDS_AFTER = frozenset(
    {
        "programming",
        "language",
        "developer",
        "developers",
        "engineer",
        "engineers",
        "framework",
        "library",
        "experience",
        "proficiency",
        "skills",
        "scripting",
    }
)
_WORDS_BEFORE = frozenset({"in", "with", "using", "and", "or"})
# "R&D", "Go-to-market", "Go's": a symbol glued to the match means it is part of another word.
_GLUE = frozenset("&-'’")
_FLAGS = frozenset({"cs", "ctx"})


@dataclass(frozen=True)
class Skill:
    id: int
    name: str
    category: str
    aliases: tuple[str, ...]


@dataclass(frozen=True)
class _Term:
    skill_id: int
    text: str
    case_sensitive: bool
    needs_context: bool


class Vocabulary:
    def __init__(self, skills: Sequence[Skill], terms: Sequence[_Term], version: str) -> None:
        self.skills = tuple(skills)
        self.version = version
        self._names = {skill.id: skill.name for skill in skills}

        by_key: dict[str, list[_Term]] = defaultdict(list)
        for term in terms:
            by_key[term.text.lower()].append(term)
        automaton = ahocorasick.Automaton()
        for key, key_terms in by_key.items():
            automaton.add_word(key, (key, tuple(key_terms)))
        automaton.make_automaton()
        self._automaton = automaton

    @classmethod
    def load(cls, path: Path = VOCAB_PATH) -> "Vocabulary":
        raw = path.read_bytes()
        skills: list[Skill] = []
        terms: list[_Term] = []
        seen_ids: set[int] = set()
        seen_terms: dict[str, int] = {}

        for lineno, line in enumerate(raw.decode("utf-8").splitlines(), start=1):
            if not line.strip() or line.startswith("#"):
                continue
            where = f"{path.name}:{lineno}"
            columns = line.split("\t")
            if len(columns) != 5:
                raise ValueError(f"{where}: expected 5 tab-separated columns, got {len(columns)}")
            raw_id, name, category, raw_aliases, raw_flags = columns
            skill_id = int(raw_id)
            if skill_id in seen_ids:
                raise ValueError(f"{where}: duplicate id {skill_id}")
            seen_ids.add(skill_id)

            flags = {flag for flag in raw_flags.split(",") if flag}
            if flags - _FLAGS:
                raise ValueError(f"{where}: unknown flags {sorted(flags - _FLAGS)}")

            entry_terms = [_Term(skill_id, name, "cs" in flags, "ctx" in flags)]
            aliases: list[str] = []
            for alias in filter(None, raw_aliases.split("|")):
                strict, contextual = alias.startswith("^"), alias.startswith("?")
                text = alias[1:] if strict or contextual else alias
                entry_terms.append(_Term(skill_id, text, strict, strict or contextual))
                aliases.append(text)

            for term in entry_terms:
                key = term.text.lower()
                if key in seen_terms:
                    raise ValueError(f"{where}: {term.text!r} already used by id {seen_terms[key]}")
                seen_terms[key] = skill_id
            terms.extend(entry_terms)
            skills.append(Skill(skill_id, name, category, tuple(aliases)))

        version = f"{hashlib.sha256(raw).hexdigest()[:10]}-{MATCHER_VERSION}"
        return cls(skills, terms, version)

    def names(self, skill_ids: Iterable[int]) -> list[str]:
        return [self._names[skill_id] for skill_id in skill_ids]

    def extract(self, text: str) -> list[int]:
        """Skill ids found in `text`, sorted. Longest match wins on overlaps."""
        lowered = _lower_same_length(text)
        found: list[tuple[int, int, int]] = []  # (start, end, skill_id)
        for last, (key, key_terms) in self._automaton.iter(lowered):
            start, end = last - len(key) + 1, last + 1
            if not _on_word_boundary(lowered, start, end):
                continue
            for term in key_terms:
                if term.case_sensitive and text[start:end] != term.text:
                    continue
                if term.needs_context and not _has_list_context(
                    lowered,
                    start,
                    end,
                    allow_period=term.case_sensitive,
                    capitalized=text[start].isupper(),
                ):
                    continue
                found.append((start, end, term.skill_id))

        found.sort(key=lambda m: (-(m[1] - m[0]), m[0]))
        taken: list[tuple[int, int]] = []
        chosen: set[int] = set()
        for start, end, skill_id in found:
            if any(start < t_end and t_start < end for t_start, t_end in taken):
                continue
            taken.append((start, end))
            chosen.add(skill_id)
        return sorted(chosen)


def _lower_same_length(text: str) -> str:
    """Lower-case without changing length, so match offsets index the original."""
    lowered = text.lower()
    if len(lowered) == len(text):
        return lowered
    return "".join(c.lower() if len(c.lower()) == 1 else c for c in text)


def _on_word_boundary(lowered: str, start: int, end: int) -> bool:
    if start > 0 and lowered[start - 1] in _WORD_CHARS:
        return False
    if end < len(lowered):
        following = lowered[end]
        if following in _WORD_CHARS:
            return False
        # "C" must not match inside "C++" or "C#".
        if following in "+#" and lowered[end - 1] not in "+#":
            return False
    return True


def _has_list_context(
    lowered: str, start: int, end: int, *, allow_period: bool, capitalized: bool
) -> bool:
    """True when the match sits where a skill list would: "Python, Go", "Go\\n", "in Excel".

    Punctuation beside the match is the strong signal. Weaker signals (the match ends its
    line, or follows "in" / "and") only count when it is capitalised, so "in Excel" matches
    and "in spring" does not. A one- or two-letter match ("C", "R", "Go") gets no word-before
    signal at all: "and C suite" is not a language.
    """
    if (end < len(lowered) and lowered[end] in _GLUE) or (
        start > 0 and lowered[start - 1] in _GLUE
    ):
        return False
    before = start
    while before > 0 and lowered[before - 1] in " \t":
        before -= 1
    previous_char = lowered[before - 1] if before > 0 else "\n"

    after = end
    while after < len(lowered) and lowered[after] in " \t":
        after += 1
    next_char = lowered[after] if after < len(lowered) else "\n"

    if previous_char in _LEFT_PUNCT or next_char in _RIGHT_PUNCT:
        return True
    if allow_period and next_char == ".":
        return True
    if _letters_from(lowered, after) in _WORDS_AFTER:
        return True
    if not capitalized:
        return False
    if next_char == "\n":
        return True
    return end - start > 2 and _letters_before(lowered, before) in _WORDS_BEFORE


def _letters_from(text: str, index: int) -> str:
    stop = index
    while stop < len(text) and text[stop].isalpha():
        stop += 1
    return text[index:stop]


def _letters_before(text: str, index: int) -> str:
    start = index
    while start > 0 and text[start - 1].isalpha():
        start -= 1
    return text[start:index]
