"""Turning raw posting text into clean, comparable records."""

import hashlib
import html
import re
import unicodedata
from dataclasses import dataclass
from enum import StrEnum

MAX_DESCRIPTION_CHARS = 20_000  # keeps the tsvector column far below its 1 MB limit
MIN_DESCRIPTION_CHARS = 150
MAX_TITLE_CHARS = 300
MAX_COMPANY_CHARS = 200
MAX_LOCATION_CHARS = 200
MAX_URL_CHARS = 2000


@dataclass(frozen=True)
class RawJob:
    external_id: str
    title: str
    company: str
    location: str
    description: str
    remote: bool
    url: str = ""


@dataclass(frozen=True)
class CleanJob:
    external_id: str
    title: str
    company: str
    location: str | None
    description: str
    remote: bool
    # Not part of content_hash: a changed link alone does not re-embed the job.
    url: str | None = None


class Rejection(StrEnum):
    MISSING_FIELD = "missing_field"
    TOO_SHORT = "too_short"
    NOT_ENGLISH = "not_english"


# Only well-known tags are touched, so text such as "salary <$50k and >$30k" survives.
_LIST_ITEM = re.compile(r"<li\b[^>]*>", re.IGNORECASE)
_BLOCK_TAG = re.compile(
    r"</?(?:br|p|div|ul|ol|h[1-6]|table|tr|hr|blockquote|pre|header|footer)\b[^>]*>", re.IGNORECASE
)
_INLINE_TAG = re.compile(
    r"</?(?:li|span|strong|b|em|i|u|a|font|td|th|tbody|thead|section|article|small|sup|sub)\b[^>]*>",
    re.IGNORECASE,
)
# NUL is illegal in Postgres text; the rest are invisible noise.
_CONTROL = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u200b-\u200d\u2060\ufeff]")
_SPACES = re.compile(r"[ \t\f\v]+")
_BLANK_LINES = re.compile(r"\n{3,}")

_STOPWORDS = frozenset(
    "the and of to a in for with is on that are as be will you our we or by at from this your "
    "an have has it all can their who they not if but which other such".split()
)
_WORD = re.compile(r"[a-z']+")


def _strip_tags(text: str) -> str:
    text = _LIST_ITEM.sub("\n• ", text)
    text = _BLOCK_TAG.sub("\n", text)
    return _INLINE_TAG.sub("", text)


def clean_text(text: str) -> str:
    """Plain text with newlines kept: no markup, no control characters, tidy whitespace."""
    text = _strip_tags(text)
    text = _strip_tags(html.unescape(text))  # second pass catches escaped tags (&lt;p&gt;)
    text = unicodedata.normalize("NFKC", text).replace("**", "")
    text = _CONTROL.sub("", text).replace("\r\n", "\n").replace("\r", "\n")
    text = "\n".join(_SPACES.sub(" ", line).strip() for line in text.split("\n"))
    return _BLANK_LINES.sub("\n\n", text).strip()


def _single_line(text: str) -> str:
    return " ".join(text.split())


def looks_english(text: str) -> bool:
    """Cheap language check: English prose is full of function words and plain ASCII."""
    letters = [c for c in text[:2000] if c.isalpha()]
    if not letters or sum(1 for c in letters if ord(c) > 127) / len(letters) > 0.1:
        return False
    words = _WORD.findall(text[:3000].lower())[:300]
    if len(words) < 20:
        return False
    return sum(1 for w in words if w in _STOPWORDS) / len(words) >= 0.18


def source_of(external_id: str) -> str:
    """An external id is "<source>:<id>"; the source may contain colons itself."""
    return external_id.rpartition(":")[0]


def _clean_url(url: str) -> str | None:
    """Only plain web links: the value ends up in a link a candidate may click."""
    url = url.strip()
    if len(url) > MAX_URL_CHARS or not url.lower().startswith(("https://", "http://")):
        return None
    if any(char.isspace() or ord(char) < 32 for char in url):
        return None
    return url


def clean_record(raw: RawJob) -> CleanJob | Rejection:
    external_id = raw.external_id.strip()
    title = _single_line(clean_text(raw.title))[:MAX_TITLE_CHARS]
    company = _single_line(clean_text(raw.company))[:MAX_COMPANY_CHARS]
    description = clean_text(raw.description)[:MAX_DESCRIPTION_CHARS].rstrip()
    if not (external_id and title and company and description):
        return Rejection.MISSING_FIELD
    if len(description) < MIN_DESCRIPTION_CHARS:
        return Rejection.TOO_SHORT
    if not looks_english(f"{title}\n{description}"):
        return Rejection.NOT_ENGLISH
    location = _single_line(clean_text(raw.location))[:MAX_LOCATION_CHARS] or None
    return CleanJob(
        external_id, title, company, location, description, raw.remote, _clean_url(raw.url)
    )


def _squash(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", text.lower()))


def duplicate_key(job: CleanJob) -> str:
    """Same title, company and description (ignoring case and punctuation) = same posting."""
    payload = "\x1f".join((_squash(job.title), _squash(job.company), _squash(job.description)))
    return hashlib.sha256(payload.encode()).hexdigest()


def content_hash(job: CleanJob) -> bytes:
    """Changes whenever any stored field changes; decides whether a row is re-imported."""
    fields = (
        job.title,
        job.company,
        job.location or "",
        "1" if job.remote else "0",
        job.description,
    )
    return hashlib.sha256("\x1f".join(fields).encode()).digest()
