"""Job-board adapters. Offline: HTTP is answered by httpx.MockTransport."""

import html
import json
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

from app.ingest.ats import (
    MAX_ATTEMPTS,
    FeedError,
    SourceConfigError,
    SourceSpec,
    fetch_source,
    load_sources,
    parse_greenhouse,
    parse_lever,
)
from app.ingest.clean import CleanJob, RawJob, clean_record, source_of

GREENHOUSE = SourceSpec("greenhouse", "acme", "Acme Corp")
LEVER = SourceSpec("lever", "acme", "Acme Corp")

BODY = (
    "We are looking for an engineer to join our team and build the services that our customers "
    "use every day. You will work with Python and PostgreSQL, and you will help the rest of the "
    "team to improve what we have built."
)


def greenhouse_job(**overrides: object) -> dict[str, object]:
    job: dict[str, object] = {
        "id": 101,
        "title": "Backend Engineer",
        "company_name": "Something Else Inc",
        "location": {"name": "Remote - US"},
        "absolute_url": "https://boards.greenhouse.io/acme/jobs/101",
        "content": f"&lt;p&gt;{BODY}&lt;/p&gt;&lt;ul&gt;&lt;li&gt;Python&lt;/li&gt;&lt;/ul&gt;",
        "language": "en",
    }
    return job | overrides


def lever_posting(**overrides: object) -> dict[str, object]:
    posting: dict[str, object] = {
        "id": "abc-1",
        "text": "Platform Engineer",
        "categories": {"location": "New York", "allLocations": ["New York", "Remote"]},
        "descriptionPlain": BODY,
        "lists": [{"text": "Requirements", "content": "<li>Python</li><li>Docker</li>"}],
        "additionalPlain": "We are an equal opportunity employer.",
        "hostedUrl": "https://jobs.lever.co/acme/abc-1",
        "workplaceType": "hybrid",
    }
    return posting | overrides


# ------------------------------------------------------------------------------ parsing


def test_greenhouse_job_becomes_a_raw_job() -> None:
    (job,) = parse_greenhouse(GREENHOUSE, {"jobs": [greenhouse_job()]})

    assert job.external_id == "greenhouse:acme:101"
    assert source_of(job.external_id) == "greenhouse:acme"
    assert job.company == "Acme Corp"  # the configured name, not the feed's
    assert (job.title, job.location, job.remote) == ("Backend Engineer", "Remote - US", True)
    assert job.url == "https://boards.greenhouse.io/acme/jobs/101"


def test_greenhouse_description_is_unescaped_and_stripped_by_cleaning() -> None:
    (raw,) = parse_greenhouse(GREENHOUSE, {"jobs": [greenhouse_job()]})

    cleaned = clean_record(raw)

    assert isinstance(cleaned, CleanJob)
    assert "<" not in cleaned.description and "&lt;" not in cleaned.description
    assert "• Python" in cleaned.description


def test_greenhouse_entities_inside_the_html_are_decoded_too() -> None:
    # The feed escapes the whole HTML once, so the HTML's own "&nbsp;" arrives as "&amp;nbsp;".
    html_body = f"<p>{BODY}</p><p>R&amp;D&nbsp;team &mdash; salary &lt;$50k</p>"
    (raw,) = parse_greenhouse(
        GREENHOUSE, {"jobs": [greenhouse_job(content=html.escape(html_body))]}
    )

    cleaned = clean_record(raw)

    assert isinstance(cleaned, CleanJob)
    assert cleaned.description.endswith("R&D team — salary <$50k")


def test_greenhouse_job_without_an_id_is_skipped() -> None:
    payload = {"jobs": [greenhouse_job(id=None), "junk", greenhouse_job(id=7)]}

    assert [j.external_id for j in parse_greenhouse(GREENHOUSE, payload)] == ["greenhouse:acme:7"]


def test_greenhouse_location_that_is_not_remote() -> None:
    (job,) = parse_greenhouse(GREENHOUSE, {"jobs": [greenhouse_job(location={"name": "Berlin"})]})

    assert job.remote is False


@pytest.mark.parametrize("payload", [[], {}, {"jobs": "no"}, {"error": "x"}, None, "text"])
def test_greenhouse_response_that_is_not_a_feed_is_an_error_not_an_empty_list(
    payload: object,
) -> None:
    with pytest.raises(FeedError):
        parse_greenhouse(GREENHOUSE, payload)


def test_greenhouse_empty_feed_is_valid() -> None:
    assert parse_greenhouse(GREENHOUSE, {"jobs": [], "meta": {"total": 0}}) == []


def test_lever_posting_includes_lists_and_closing_text() -> None:
    (raw,) = parse_lever(LEVER, [lever_posting()])

    assert raw.external_id == "lever:acme:abc-1"
    assert (raw.title, raw.location, raw.remote) == ("Platform Engineer", "New York", False)
    assert raw.url == "https://jobs.lever.co/acme/abc-1"
    cleaned = clean_record(raw)
    assert isinstance(cleaned, CleanJob)
    assert "Requirements" in cleaned.description
    assert "• Docker" in cleaned.description  # the requirements list is not lost
    assert "equal opportunity" in cleaned.description


def test_lever_remote_comes_from_workplace_type_or_the_location() -> None:
    by_type = parse_lever(LEVER, [lever_posting(workplaceType="remote")])[0]
    by_place = parse_lever(
        LEVER, [lever_posting(categories={"location": "Remote (US)"}, workplaceType="onsite")]
    )[0]

    assert by_type.remote and by_place.remote


def test_lever_location_falls_back_to_all_locations() -> None:
    posting = lever_posting(categories={"allLocations": ["Austin", "Denver"]})

    assert parse_lever(LEVER, [posting])[0].location == "Austin, Denver"


def test_lever_repeated_posting_is_kept_once() -> None:
    postings = [lever_posting(), lever_posting(), lever_posting(id="abc-2")]

    assert [j.external_id for j in parse_lever(LEVER, postings)] == [
        "lever:acme:abc-1",
        "lever:acme:abc-2",
    ]


@pytest.mark.parametrize("payload", [{}, {"jobs": []}, "x", None])
def test_lever_response_that_is_not_a_list_is_an_error(payload: object) -> None:
    with pytest.raises(FeedError):
        parse_lever(LEVER, payload)


# --------------------------------------------------------------------------- urls


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://jobs.example.com/1", "https://jobs.example.com/1"),
        ("  http://jobs.example.com/1  ", "http://jobs.example.com/1"),
        ("javascript:alert(1)", None),
        ("//jobs.example.com/1", None),
        ("https://jobs.example.com/a b", None),
        ("https://x.com/" + "a" * 2000, None),
        ("", None),
    ],
)
def test_only_plain_web_links_are_stored(url: str, expected: str | None) -> None:
    raw = RawJob("t:1", "Engineer", "Acme", "", BODY, False, url)

    cleaned = clean_record(raw)

    assert isinstance(cleaned, CleanJob)
    assert cleaned.url == expected


# ------------------------------------------------------------------------ config


def write_config(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


def test_config_is_read(tmp_path: Path) -> None:
    path = write_config(
        tmp_path / "s.toml",
        '[[sources]]\nkind = "greenhouse"\nboard = "acme"\ncompany = " Acme "\n'
        '[[sources]]\nkind = "lever"\nboard = "acme.eu"\ncompany = "Acme EU"\neu = true\n',
    )

    specs = load_sources(path)

    assert [s.source for s in specs] == ["greenhouse:acme", "lever:acme.eu"]
    assert specs[0].company == "Acme" and specs[1].eu is True


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("", "at least one"),
        ('[[sources]]\nkind = "workday"\nboard = "a"\ncompany = "A"\n', "kind must be"),
        ('[[sources]]\nkind = "lever"\nboard = "../etc"\ncompany = "A"\n', "board must be"),
        ('[[sources]]\nkind = "lever"\nboard = "a b"\ncompany = "A"\n', "board must be"),
        ('[[sources]]\nkind = "lever"\nboard = "a"\ncompany = " "\n', "company is required"),
        ('[[sources]]\nkind = "lever"\nboard = "a"\ncompany = "A"\nurl = "x"\n', "unknown keys"),
        ('[[sources]]\nkind = "greenhouse"\nboard = "a"\ncompany = "A"\neu = true\n', "eu is"),
        (
            '[[sources]]\nkind = "lever"\nboard = "a"\ncompany = "A"\n'
            '[[sources]]\nkind = "lever"\nboard = "a"\ncompany = "B"\n',
            "listed twice",
        ),
    ],
)
def test_bad_config_is_rejected_with_a_reason(tmp_path: Path, text: str, message: str) -> None:
    with pytest.raises(SourceConfigError, match=message):
        load_sources(write_config(tmp_path / "s.toml", text))


def test_the_shipped_config_is_valid() -> None:
    specs = load_sources(Path(__file__).resolve().parents[2] / "config" / "job_sources.toml")

    assert specs and len({s.source for s in specs}) == len(specs)


# ------------------------------------------------------------------------ fetching

Handler = Callable[[httpx.Request], httpx.Response]


class Recorder:
    """Stands in for asyncio.sleep so retries take no time and can be inspected."""

    def __init__(self) -> None:
        self.waits: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.waits.append(seconds)


def client_for(handler: Handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_greenhouse_is_read_with_content() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"jobs": [greenhouse_job()]})

    async with client_for(handler) as client:
        jobs = await fetch_source(client, GREENHOUSE, sleep=Recorder())

    assert len(jobs) == 1
    assert str(seen[0].url) == "https://boards-api.greenhouse.io/v1/boards/acme/jobs?content=true"


async def test_lever_is_read_page_by_page_until_an_empty_page() -> None:
    pages = {0: [lever_posting(id="a"), lever_posting(id="b")], 2: [lever_posting(id="c")], 3: []}
    skips: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        skip = int(request.url.params["skip"])
        skips.append(skip)
        assert request.url.params["mode"] == "json"
        return httpx.Response(200, json=pages[skip])

    async with client_for(handler) as client:
        jobs = await fetch_source(client, LEVER, sleep=Recorder())

    assert [j.external_id for j in jobs] == ["lever:acme:a", "lever:acme:b", "lever:acme:c"]
    assert skips == [0, 2, 3]  # skips by what it holds, so a short page loses nothing


async def test_lever_eu_boards_use_the_eu_host() -> None:
    hosts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        hosts.append(request.url.host)
        return httpx.Response(200, json=[])

    eu = SourceSpec("lever", "acme", "Acme", eu=True)
    async with client_for(handler) as client:
        await fetch_source(client, eu, sleep=Recorder())

    assert hosts == ["api.eu.lever.co"]


async def test_temporary_errors_are_retried_with_backoff_then_succeed() -> None:
    answers = [httpx.Response(503), httpx.Response(502), httpx.Response(200, json={"jobs": []})]
    sleeper = Recorder()

    async with client_for(lambda request: answers.pop(0)) as client:
        assert await fetch_source(client, GREENHOUSE, sleep=sleeper) == []

    assert sleeper.waits == [1.0, 2.0]


async def test_retry_after_is_honoured_but_capped() -> None:
    answers = [
        httpx.Response(429, headers={"Retry-After": "7"}),
        httpx.Response(429, headers={"Retry-After": "100000"}),
        httpx.Response(200, json={"jobs": []}),
    ]
    sleeper = Recorder()

    async with client_for(lambda request: answers.pop(0)) as client:
        await fetch_source(client, GREENHOUSE, sleep=sleeper)

    assert sleeper.waits == [7.0, 60.0]


async def test_gives_up_after_the_last_attempt() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(500)

    sleeper = Recorder()
    async with client_for(handler) as client:
        with pytest.raises(FeedError, match="gave up"):
            await fetch_source(client, GREENHOUSE, sleep=sleeper)

    assert calls == MAX_ATTEMPTS and len(sleeper.waits) == MAX_ATTEMPTS - 1


async def test_network_failures_are_retried_too() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise httpx.ConnectTimeout("slow")
        return httpx.Response(200, json={"jobs": []})

    async with client_for(handler) as client:
        assert await fetch_source(client, GREENHOUSE, sleep=Recorder()) == []

    assert calls == 2


@pytest.mark.parametrize("status", [301, 400, 403, 404])
async def test_other_statuses_fail_at_once_without_retry(status: int) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(status, headers={"Location": "https://elsewhere.example/"})

    async with client_for(handler) as client:
        with pytest.raises(FeedError, match=str(status)):
            await fetch_source(client, GREENHOUSE, sleep=Recorder())

    assert calls == 1  # a redirect is reported, not followed


async def test_a_body_that_is_not_json_is_an_error() -> None:
    async with client_for(
        lambda request: httpx.Response(200, text="<html>maintenance</html>")
    ) as c:
        with pytest.raises(FeedError, match="not JSON"):
            await fetch_source(c, GREENHOUSE, sleep=Recorder())


async def test_an_oversized_response_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.ingest.ats.MAX_RESPONSE_BYTES", 1000)
    body = json.dumps({"jobs": [greenhouse_job(content="x" * 5000)]})

    async with client_for(lambda request: httpx.Response(200, text=body)) as client:
        with pytest.raises(FeedError, match="larger than"):
            await fetch_source(client, GREENHOUSE, sleep=Recorder())
