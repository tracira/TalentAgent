"""Stage one: fetch candidate jobs from Postgres.

`recall` is what the API serves. `keyword_search` is the baseline the evaluation compares it
with; it is kept here so both read the same table with the same filters.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import ColumnElement, Select, func, literal_column, select, text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.db.models import Job
from app.matching.rerank import Recalled


@dataclass(frozen=True)
class Filters:
    remote: bool | None = None
    location: str | None = None  # case-insensitive substring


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
        # strpos, not LIKE: % and _ in the input are ordinary characters.
        query = query.where(func.strpos(func.lower(Job.location), filters.location.lower()) > 0)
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


async def recall(
    connection: AsyncConnection,
    vector: Sequence[float] | Any,
    model_version: str,
    *,
    limit: int,
    ef_search: int,
    filters: Filters = Filters(),
) -> list[Recalled]:
    """The `limit` open jobs nearest to `vector` by cosine distance (HNSW).

    Must run inside a transaction, which scopes the index settings to this query.
    """
    await connection.execute(_TUNE_HNSW, {"ef_search": str(ef_search)})
    distance = Job.embedding.cosine_distance(vector)
    query = _filtered(select(*_COLUMNS, (1 - distance).label("similarity")), filters).where(
        Job.model_version == model_version
    )
    # ORDER BY must be the bare distance, ascending, or the index is not used.
    result = await connection.execute(query.order_by(distance).limit(limit))
    return [_recalled(row) for row in result]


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
