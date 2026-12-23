"""Request and response bodies. Limits live here so bad input never reaches the database."""

from datetime import datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    StringConstraints,
    model_validator,
)

from app.ingest.clean import (
    MAX_COMPANY_CHARS,
    MAX_DESCRIPTION_CHARS,
    MAX_LOCATION_CHARS,
    MAX_TITLE_CHARS,
)

MAX_PROFILE_CHARS = 20_000


def storable(value: str) -> str:
    """Reject what Postgres cannot store: NUL, and half of a surrogate pair."""
    if "\x00" in value:
        raise ValueError("must not contain NUL characters")
    try:
        value.encode()
    except UnicodeEncodeError:
        raise ValueError("must be valid Unicode text") from None
    return value


ProfileText = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_PROFILE_CHARS),
    AfterValidator(storable),
]
Title = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_TITLE_CHARS),
    AfterValidator(storable),
]
Company = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_COMPANY_CHARS),
    AfterValidator(storable),
]
Location = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_LOCATION_CHARS),
    AfterValidator(storable),
]
Description = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_DESCRIPTION_CHARS),
    AfterValidator(storable),
]


class _Request(BaseModel):
    model_config = ConfigDict(extra="forbid")  # a misspelt field is an error, not ignored


class ProfileIn(_Request):
    profile_text: ProfileText


class ProfileOut(BaseModel):
    candidate_id: UUID
    profile_version: int
    skills: list[str]
    changed: bool


class MatchOut(BaseModel):
    job_id: int
    title: str
    company: str
    location: str | None
    other_locations: list[str]
    remote: bool
    url: str | None
    score: float
    similarity: float
    matched_skills: list[str]
    missing_skills: list[str]


class MatchesOut(BaseModel):
    candidate_id: UUID
    profile_version: int
    matches: list[MatchOut]


class JobIn(_Request):
    title: Title
    company: Company
    location: Location | None = None
    remote: bool = False
    description: Description
    url: HttpUrl | None = None  # http and https only


class JobPatch(_Request):
    """Only the fields sent are changed. `location` and `url` may be cleared with null."""

    title: Title | None = None
    company: Company | None = None
    location: Location | None = None
    remote: bool | None = None
    description: Description | None = None
    url: HttpUrl | None = None
    status: Literal["open", "closed"] | None = None

    @model_validator(mode="after")
    def _required_fields_cannot_be_null(self) -> Self:
        for name in ("title", "company", "remote", "description", "status"):
            if name in self.model_fields_set and getattr(self, name) is None:
                raise ValueError(f"{name} cannot be null")
        return self


class JobOut(BaseModel):
    id: int
    external_id: str
    title: str
    company: str
    location: str | None
    remote: bool
    url: str | None
    status: str
    skills: list[str]


class ApplicationIn(_Request):
    candidate_id: UUID
    job_id: int = Field(ge=1, le=2**63 - 1)


class ApplicationOut(BaseModel):
    id: UUID
    candidate_id: UUID
    job_id: int
    created_at: datetime
