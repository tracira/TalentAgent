"""Public job boards of Greenhouse and Lever.

Both publish a company's open jobs as JSON, with no authentication, so the company can build
its own careers page. Lever's documentation says outright that published postings are public
and may be scraped by third parties. We read each board once per run, one request at a time.

Everything here is untrusted input: sizes are capped, shapes are checked, and a response that
does not look like a job feed is an error, never an empty list. "Empty" would make the sync
close every job of that company.
"""

import asyncio
import html
import json
import re
import tomllib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import httpx

from app.ingest.clean import RawJob

USER_AGENT = "talentagent-job-sync/0.1"
GREENHOUSE_URL = "https://boards-api.greenhouse.io/v1/boards/{board}/jobs"
LEVER_URL = "https://api.lever.co/v0/postings/{board}"
LEVER_EU_URL = "https://api.eu.lever.co/v0/postings/{board}"

MAX_RESPONSE_BYTES = 64 * 1024 * 1024  # the largest board seen so far is about 11 MB
MAX_ATTEMPTS = 4
MAX_WAIT_SECONDS = 60.0
REQUEST_PAUSE_SECONDS = 1.0
LEVER_PAGE_SIZE = 100
LEVER_MAX_PAGES = 200

_BOARD_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")
_RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})

Sleep = Callable[[float], Awaitable[None]]


class FeedError(RuntimeError):
    """A board could not be read, or its response was not a job feed."""


class SourceConfigError(ValueError):
    pass


@dataclass(frozen=True)
class SourceSpec:
    kind: Literal["greenhouse", "lever"]
    board: str  # the token in the board's URL
    company: str  # display name; stored on every job of the board
    eu: bool = False  # Lever's EU instance

    @property
    def source(self) -> str:
        return f"{self.kind}:{self.board}"


def load_sources(path: Path) -> list[SourceSpec]:
    with path.open("rb") as handle:
        data = tomllib.load(handle)
    entries = data.get("sources")
    if not isinstance(entries, list) or not entries:
        raise SourceConfigError(f"{path.name}: add at least one [[sources]] entry")

    specs: list[SourceSpec] = []
    for number, entry in enumerate(entries, start=1):
        where = f"{path.name}: source #{number}"
        if not isinstance(entry, dict):
            raise SourceConfigError(f"{where}: expected a table")
        unknown = sorted(set(entry) - {"kind", "board", "company", "eu"})
        if unknown:
            raise SourceConfigError(f"{where}: unknown keys {unknown}")
        kind: Any = entry.get("kind")
        if kind not in ("greenhouse", "lever"):
            raise SourceConfigError(f"{where}: kind must be 'greenhouse' or 'lever', not {kind!r}")
        board = entry.get("board")
        if not isinstance(board, str) or not _BOARD_TOKEN.fullmatch(board):
            raise SourceConfigError(f"{where}: board must be the token from the board's URL")
        company = entry.get("company")
        if not isinstance(company, str) or not company.strip():
            raise SourceConfigError(f"{where}: company is required")
        eu = entry.get("eu", False)
        if not isinstance(eu, bool) or (eu and kind != "lever"):
            raise SourceConfigError(f"{where}: eu is a true/false setting for lever boards only")
        spec = SourceSpec(kind, board, company.strip(), eu)
        if any(other.source == spec.source for other in specs):
            raise SourceConfigError(f"{where}: {spec.source} is listed twice")
        specs.append(spec)
    return specs


def make_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        timeout=httpx.Timeout(30.0, connect=10.0),
        follow_redirects=False,  # a moved board is reported, not followed to somewhere else
    )


# ---------------------------------------------------------------------------- fetching


def _retry_wait(response: httpx.Response, fallback: float) -> float:
    try:
        seconds = float(response.headers.get("Retry-After", ""))
    except ValueError:
        return fallback  # absent, or an HTTP date: use our own backoff
    return min(max(seconds, 0.0), MAX_WAIT_SECONDS)


async def _read_capped(response: httpx.Response, url: str) -> bytes:
    chunks: list[bytes] = []
    size = 0
    async for chunk in response.aiter_bytes():
        size += len(chunk)
        if size > MAX_RESPONSE_BYTES:
            raise FeedError(f"{url}: response is larger than {MAX_RESPONSE_BYTES // 2**20} MB")
        chunks.append(chunk)
    return b"".join(chunks)


async def _get_json(
    client: httpx.AsyncClient, url: str, params: dict[str, str | int], sleep: Sleep
) -> Any:
    """GET with a few retries on timeouts, 429 and 5xx. Anything else fails at once."""
    problem = "no attempt made"
    for attempt in range(1, MAX_ATTEMPTS + 1):
        wait = min(2.0 ** (attempt - 1), MAX_WAIT_SECONDS)
        try:
            async with client.stream("GET", url, params=params) as response:
                if response.status_code == 200:
                    body = await _read_capped(response, url)
                    try:
                        return json.loads(body)
                    except ValueError as exc:
                        raise FeedError(f"{url}: response is not JSON") from exc
                if response.status_code not in _RETRY_STATUSES:
                    raise FeedError(f"{url}: HTTP {response.status_code}")
                problem = f"HTTP {response.status_code}"
                wait = _retry_wait(response, wait)
        except httpx.TransportError as exc:
            problem = type(exc).__name__
        if attempt < MAX_ATTEMPTS:
            await sleep(wait)
    raise FeedError(f"{url}: gave up after {MAX_ATTEMPTS} attempts ({problem})")


async def fetch_source(
    client: httpx.AsyncClient, spec: SourceSpec, *, sleep: Sleep = asyncio.sleep
) -> list[RawJob]:
    if spec.kind == "greenhouse":
        # No paging: one response holds every job. content=true adds the descriptions.
        url = GREENHOUSE_URL.format(board=spec.board)
        return parse_greenhouse(spec, await _get_json(client, url, {"content": "true"}, sleep))

    url = (LEVER_EU_URL if spec.eu else LEVER_URL).format(board=spec.board)
    postings: list[Any] = []
    for _ in range(LEVER_MAX_PAGES):
        # Skip by what we already hold, not by the page size, in case a page comes back short.
        params: dict[str, str | int] = {
            "mode": "json",
            "skip": len(postings),
            "limit": LEVER_PAGE_SIZE,
        }
        page = await _get_json(client, url, params, sleep)
        if not isinstance(page, list):
            raise FeedError(f"{spec.source}: unexpected response (not a list of postings)")
        if not page:
            return parse_lever(spec, postings)
        postings.extend(page)
        await sleep(REQUEST_PAUSE_SECONDS)
    raise FeedError(f"{spec.source}: more than {LEVER_MAX_PAGES} pages; refusing to continue")


# ---------------------------------------------------------------------------- parsing


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def _mentions_remote(location: str) -> bool:
    return "remote" in location.lower()


def parse_greenhouse(spec: SourceSpec, payload: object) -> list[RawJob]:
    jobs = payload.get("jobs") if isinstance(payload, dict) else None
    if not isinstance(jobs, list):
        raise FeedError(f"{spec.source}: unexpected response (no 'jobs' list)")
    result: list[RawJob] = []
    for job in jobs:
        if not isinstance(job, dict) or job.get("id") is None:
            continue  # cannot be tracked without an id
        location = job.get("location")
        place = _text(location.get("name")) if isinstance(location, dict) else ""
        result.append(
            RawJob(
                external_id=f"{spec.source}:{job['id']}",
                title=_text(job.get("title")),
                company=spec.company,
                location=place,
                # The feed escapes the whole HTML once. Undo that here, so that cleaning sees
                # real HTML and also decodes the entities written inside it.
                description=html.unescape(_text(job.get("content"))),
                remote=_mentions_remote(place),
                url=_text(job.get("absolute_url")),
            )
        )
    return result


def _lever_description(posting: dict[str, Any]) -> str:
    """The body, then the lists (requirements, benefits), then the closing text."""
    parts = [_text(posting.get("descriptionPlain")) or _text(posting.get("openingPlain"))]
    for item in posting.get("lists") or []:
        if isinstance(item, dict):
            parts.append(f"{_text(item.get('text'))}\n{_text(item.get('content'))}")
    parts.append(_text(posting.get("additionalPlain")))
    return "\n\n".join(part for part in parts if part.strip())


def parse_lever(spec: SourceSpec, payload: object) -> list[RawJob]:
    if not isinstance(payload, list):
        raise FeedError(f"{spec.source}: unexpected response (not a list of postings)")
    result: list[RawJob] = []
    seen: set[str] = set()
    for posting in payload:
        if not isinstance(posting, dict):
            continue
        job_id = _text(posting.get("id"))
        if not job_id or job_id in seen:  # paging can repeat a posting that moved meanwhile
            continue
        seen.add(job_id)
        categories = posting.get("categories")
        categories = categories if isinstance(categories, dict) else {}
        place = _text(categories.get("location"))
        if not place and isinstance(categories.get("allLocations"), list):
            place = ", ".join(_text(item) for item in categories["allLocations"] if item)
        result.append(
            RawJob(
                external_id=f"{spec.source}:{job_id}",
                title=_text(posting.get("text")),
                company=spec.company,
                location=place,
                description=_lever_description(posting),
                remote=posting.get("workplaceType") == "remote" or _mentions_remote(place),
                url=_text(posting.get("hostedUrl")),
            )
        )
    return result
