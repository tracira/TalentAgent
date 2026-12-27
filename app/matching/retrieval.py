"""Stage one: fetch candidate jobs from Postgres.

`recall` is what the API serves. `keyword_search` is the baseline the evaluation compares it
with; it is kept here so both read the same table with the same filters.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

import numpy as np
from pgvector import Vector
from sqlalchemy import ColumnElement, Select, TextClause, func, literal_column, select, text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.db.models import Job
from app.matching.rerank import Recalled


@dataclass(frozen=True)
class Filters:
    remote: bool | None = None
    location: str | None = None  # words of a place, see `location_pattern`


# Postings write a US location many ways, most without saying "US". DE, IN and ID are left out
# of the state codes: after a comma they are as likely to be Germany, India and Indonesia.
_US = (
    r"\m(US|USA|United States|Alabama|Alaska|Arizona|Arkansas|California|Colorado|Connecticut|"
    r"Delaware|Florida|Georgia|Hawaii|Idaho|Illinois|Indiana|Iowa|Kansas|Kentucky|Louisiana|"
    r"Maine|Maryland|Massachusetts|Michigan|Minnesota|Mississippi|Missouri|Montana|Nebraska|"
    r"Nevada|New Hampshire|New Jersey|New Mexico|New York|North Carolina|North Dakota|Ohio|"
    r"Oklahoma|Oregon|Pennsylvania|Rhode Island|South Carolina|South Dakota|Tennessee|Texas|"
    r"Utah|Vermont|Virginia|Washington|Wisconsin|Wyoming|San Francisco|Mountain View|"
    r"Palo Alto|Seattle|Chicago|Boston|Austin|Denver|Atlanta|NYC|SF)\M|"
    r", (AL|AK|AZ|AR|CA|CO|CT|DC|FL|GA|HI|IL|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|MT|NE|NV|NH|NJ|"
    r"NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY)\M"
)
_UK = r"\m(UK|United Kingdom|England|Scotland|Wales|London)\M"
_PLACES = {
    "us": _US,
    "usa": _US,
    "u.s.": _US,
    "united states": _US,
    "uk": _UK,
    "united kingdom": _UK,
}


def location_pattern(query: str) -> str:
    """The Postgres regular expression a job's location must match.

    What was typed has to start a word: "york" finds New York, "us" no longer finds Aarhus.
    Two or three letters must be a whole word. A country has to be spelled out into the ways
    postings write it.
    """
    wanted = query.strip().lower()
    if place := _PLACES.get(wanted):
        return place
    start = r"\m" if wanted[:1].isalnum() else ""
    end = r"\M" if len(wanted) <= 3 and wanted[-1:].isalnum() else ""
    return f"(?i){start}{re.escape(wanted)}{end}"


_COLUMNS = (
    Job.id,
    Job.external_id,
    Job.title,
    Job.company,
    Job.location,
    Job.remote,
    Job.url,
    Job.skill_ids,
)

# set_config(..., true) is SET LOCAL with bind parameters. iterative_scan keeps reading the
# index when filters discard rows, so a narrow filter still fills the limit.
_TUNE_HNSW = text(
    "SELECT set_config('hnsw.ef_search', :ef_search, true), "
    "set_config('hnsw.iterative_scan', 'relaxed_order', true)"
)


def _filtered[*Ts](query: Select[*Ts], filters: Filters) -> Select[*Ts]:
    query = query.where(Job.status == "open")
    if filters.remote is not None:
        query = query.where(Job.remote.is_(filters.remote))
    if filters.location:
        query = query.where(Job.location.op("~")(location_pattern(filters.location)))
    return query


def _recalled(row: Any) -> Recalled:
    return Recalled(
        job_id=row.id,
        external_id=row.external_id,
        title=row.title,
        company=row.company,
        location=row.location,
        remote=row.remote,
        url=row.url,
        skill_ids=tuple(row.skill_ids),
        similarity=float(row.similarity),
    )


# xmin is the version of the row: any update, by anyone, changes it.
_DETAILS = text(
    "SELECT id, external_id, title, company, location, remote, url, skill_ids, xmin "
    "FROM jobs WHERE id = ANY(:ids)"
)


class JobCards:
    """What is shown about each job, kept in this process, so that a search reads only ids.

    A card is used only while the row still has the version it was read at, which the search
    returns with every id. An edit is therefore seen at once, and nothing has to be told.
    """

    def __init__(self) -> None:
        self._cards: dict[int, tuple[int, tuple[Any, ...]]] = {}

    async def fill(
        self, connection: AsyncConnection, found: Sequence[tuple[int, int, float]]
    ) -> list[Recalled]:
        """`found` is (job id, row version, similarity), best first."""
        cards = self._cards
        changed = [
            job_id
            for job_id, version, _ in found
            if (card := cards.get(job_id)) is None or card[0] != version
        ]
        if changed:
            for row in await connection.execute(_DETAILS, {"ids": changed}):
                job_id, external_id, title, company, location, remote, url, skills, version = row
                shown = (job_id, external_id, title, company, location, remote, url, tuple(skills))
                cards[job_id] = (version, shown)
        return [
            Recalled._make((*card[1], similarity))
            for job_id, _, similarity in found
            if (card := cards.get(job_id)) is not None
        ]


@lru_cache
def _search(remote: bool | None, by_location: bool) -> TextClause:
    """The vector search, built once per combination of filters."""
    where = "status = 'open' AND model_version = :model_version"
    if remote is not None:
        where += " AND remote IS true" if remote else " AND remote IS false"
    if by_location:
        where += " AND location ~ :location"
    # ORDER BY must be the bare distance, ascending, or the index is not used.
    return text(
        "SELECT id, xmin, 1 - (embedding <=> CAST(:embedding AS vector)) "  # noqa: S608
        f"FROM jobs WHERE {where} "
        "ORDER BY embedding <=> CAST(:embedding AS vector) LIMIT :limit"
    )


async def recall(
    connection: AsyncConnection,
    vector: str | Sequence[float] | Any,
    model_version: str,
    *,
    limit: int,
    ef_search: int,
    filters: Filters = Filters(),
    cards: JobCards | None = None,
) -> list[Recalled]:
    """The `limit` open jobs nearest to `vector` by cosine distance (HNSW).

    `vector` may be in Postgres's text form, as it is stored, which saves converting it twice.
    Must run inside a transaction, which scopes the index settings to this query.
    """
    await connection.execute(_TUNE_HNSW, {"ef_search": str(ef_search)})
    params: dict[str, Any] = {
        "embedding": vector
        if isinstance(vector, str)
        else Vector(np.asarray(vector, dtype=np.float32)).to_text(),
        "model_version": model_version,
        "limit": limit,
    }
    if filters.location:
        params["location"] = location_pattern(filters.location)
    result = await connection.execute(_search(filters.remote, bool(filters.location)), params)
    found = [(job_id, version, float(similarity)) for job_id, version, similarity in result]
    return await (cards or JobCards()).fill(connection, found)


async def keyword_search(
    connection: AsyncConnection,
    query_text: str,
    *,
    limit: int,
    normalization: int = 1,
    title_weight: bool = True,
    cover_density: bool = False,
    filters: Filters = Filters(),
) -> list[Recalled]:
    """Full-text baseline: jobs sharing any word of `query_text`, best ts_rank first.

    The words are OR-ed. (AND-ing a whole profile matches nothing.) The options are the
    knobs the evaluation tries on the dev profiles, so the baseline gets the same chance to
    be tuned as the system it is compared with. `similarity` holds the text rank here.
    """
    english: ColumnElement[Any] = literal_column("'english'")
    any_word = func.replace(
        func.plainto_tsquery(english, query_text).cast(Job.title.type), "&", "|"
    )
    tsquery = func.to_tsquery(literal_column("'simple'"), any_word)
    search: ColumnElement[Any] = literal_column("jobs.search")
    document = search
    if title_weight:
        document = func.setweight(func.to_tsvector(english, Job.title), literal_column("'A'")).op(
            "||"
        )(search)
    rank = (func.ts_rank_cd if cover_density else func.ts_rank)(document, tsquery, normalization)
    query = _filtered(select(*_COLUMNS, rank.label("similarity")), filters)
    query = query.where(search.op("@@")(tsquery))
    result = await connection.execute(query.order_by(rank.desc(), Job.id).limit(limit))
    return [_recalled(row) for row in result]
