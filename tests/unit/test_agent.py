"""The conversation graph, with a scripted Claude and a stand-in for the TalentAgent API."""

import copy
import json
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import httpx
import httpx2
import pytest
from anthropic import AsyncAnthropic, DefaultAsyncHttpxClient, omit
from anthropic.types.beta import BetaMessage

from app.assistant.agent import MAX_TOOL_ROUNDS, MODEL, Assistant, Busy
from app.assistant.client import TalentClient

CANDIDATE = uuid4()


def text(value: str) -> dict[str, Any]:
    return {"type": "text", "text": value}


def call(name: str, arguments: dict[str, Any], call_id: str = "toolu_1") -> dict[str, Any]:
    return {"type": "tool_use", "id": call_id, "name": name, "input": arguments}


THINKING = {"type": "thinking", "thinking": "", "signature": "signed"}


def answer(*blocks: dict[str, Any], stop: str | None = None) -> BetaMessage:
    if stop is None:
        stop = "tool_use" if any(block["type"] == "tool_use" for block in blocks) else "end_turn"
    return BetaMessage.model_validate(
        {
            "id": "msg_test",
            "type": "message",
            "role": "assistant",
            "model": MODEL,
            "content": list(blocks),
            "stop_reason": stop,
            "stop_sequence": None,
            "usage": {"input_tokens": 1, "output_tokens": 1},
        }
    )


class FakeClaude:
    """Answers with the scripted messages in turn and keeps what each request contained."""

    def __init__(self, *answers: BetaMessage | Exception) -> None:
        self.answers = list(answers)
        self.requests: list[dict[str, Any]] = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    async def _create(self, **request: Any) -> BetaMessage:
        self.requests.append(copy.deepcopy(request))
        reply = self.answers.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    def last_results(self) -> list[dict[str, Any]]:
        """The tool results in the newest request."""
        content = self.requests[-1]["messages"][-1]["content"]
        return [block for block in content if block["type"] == "tool_result"]


def job(job_id: int, title: str) -> dict[str, Any]:
    return {
        "job_id": job_id,
        "title": title,
        "company": "Acme",
        "location": "New York, NY",
        "other_locations": [],
        "remote": False,
        "url": "https://jobs.example/posting",
        "score": 0.7,
        "similarity": 0.7,
        "matched_skills": ["Python"],
        "missing_skills": ["Go"],
    }


class FakeApi:
    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        base = {"candidate_id": str(CANDIDATE), "profile_version": 1}
        if request.method == "GET":
            found = [job(7, "Backend Engineer"), job(8, "Data Engineer")]
            return httpx.Response(200, json=base | {"matches": found})
        if request.method == "PUT":
            return httpx.Response(200, json=base | {"skills": ["Python"], "changed": True})
        record = {
            "id": str(uuid4()),
            "candidate_id": str(CANDIDATE),
            "job_id": 7,
            "created_at": "2026-01-01T00:00:00Z",
        }
        return httpx.Response(201, json=record)

    def writes(self) -> list[str]:
        return [request.method for request in self.requests if request.method != "GET"]


def assistant(claude: FakeClaude, api: FakeApi, model: str = MODEL) -> Assistant:
    http = httpx.AsyncClient(base_url="http://api", transport=httpx.MockTransport(api))
    client = TalentClient(http, lambda: "token", CANDIDATE)
    return Assistant(cast(AsyncAnthropic, claude), client, model)


async def test_searching_runs_without_asking() -> None:
    claude = FakeClaude(
        answer(THINKING, call("find_jobs", {"location": "New York"})), answer(text("Two."))
    )
    api = FakeApi()

    turn = await assistant(claude, api).send(uuid4(), "Jobs in New York?", "")

    assert (turn.reply, turn.confirm) == ("Two.", None)
    assert [found.job_id for found in turn.jobs or []] == [7, 8]
    assert dict(api.requests[0].url.params) == {"limit": "10", "location": "New York"}
    first, second = claude.requests
    # The history only grows, and Claude's own message, thinking included, goes back as it came.
    assert second["messages"][: len(first["messages"])] == first["messages"]
    assert second["messages"][1]["content"][0] == THINKING
    [result] = claude.last_results()
    assert "Backend Engineer" in result["content"]
    assert "jobs.example" not in result["content"]  # the cards carry the link, not Claude


@pytest.mark.parametrize("approved", [True, False])
async def test_an_application_is_recorded_only_after_confirm(approved: bool) -> None:
    claude = FakeClaude(
        answer(call("find_jobs", {})),
        answer(text("I will note it."), call("track_application", {"job_id": 7}, "toolu_2")),
        answer(text("Done." if approved else "Left as it is.")),
    )
    api = FakeApi()
    chat, thread = assistant(claude, api), uuid4()

    asked = await chat.send(thread, "I applied for the first one", "")

    assert [(w.tool, w.job_id, w.job) for w in asked.confirm or []] == [
        ("track_application", 7, "Backend Engineer, Acme")
    ]
    assert asked.reply == "I will note it."
    assert api.writes() == []

    done = await chat.decide(thread, approved)

    assert api.writes() == (["POST"] if approved else [])
    assert done.tracked == ([7] if approved else [])
    assert done.reply == ("Done." if approved else "Left as it is.")  # nothing shown twice
    assert done.jobs is None and done.confirm is None
    [result] = claude.last_results()
    assert ("declined" in result["content"]) is not approved


async def test_a_job_that_was_never_shown_cannot_be_recorded() -> None:
    claude = FakeClaude(answer(call("track_application", {"job_id": 99})), answer(text("Sorry.")))
    api = FakeApi()

    turn = await assistant(claude, api).send(uuid4(), "Record job 99", "")

    assert turn.confirm is None and api.requests == []
    [result] = claude.last_results()
    assert result["is_error"] and "find_jobs" in result["content"]


async def test_nothing_else_happens_while_a_change_waits() -> None:
    claude = FakeClaude(answer(call("save_profile", {"profile_text": "Python developer"})))
    chat, thread = assistant(claude, FakeApi()), uuid4()

    with pytest.raises(Busy):
        await chat.decide(thread, True)  # nothing asked yet
    await chat.send(thread, "Save this: Python developer", "")
    with pytest.raises(Busy):
        await chat.send(thread, "And another thing", "")


async def test_a_confirmed_profile_is_saved_and_not_told_back() -> None:
    claude = FakeClaude(
        answer(call("save_profile", {"profile_text": "Python and Go"})),
        answer(text("Saved.")),
        answer(text("a")),
        answer(text("b")),
    )
    api = FakeApi()
    chat, thread = assistant(claude, api), uuid4()

    asked = await chat.send(thread, "I also know Go", "Python")
    assert [(w.tool, w.profile_text) for w in asked.confirm or []] == [
        ("save_profile", "Python and Go")
    ]
    saved = await chat.decide(thread, True)
    assert saved.profile is not None and saved.profile.text == "Python and Go"
    assert api.writes() == ["PUT"]

    # Claude wrote that text itself: whether or not the page has caught up, do not repeat it,
    # and above all do not hand it the old one as the current profile.
    for page_has in ("Python", "Python and Go"):
        await chat.send(thread, "thanks", page_has)
        assert claude.requests[-1]["messages"][-1]["content"] == [text("thanks")]


async def test_the_profile_is_told_once_per_change() -> None:
    claude = FakeClaude(*[answer(text("ok")) for _ in range(4)])
    chat, thread = assistant(claude, FakeApi()), uuid4()
    told = []

    for profile in ("A", "A", "B", "A"):
        await chat.send(thread, "hi", profile)
        content = claude.requests[-1]["messages"][-1]["content"]
        told.append(content[0]["text"] if len(content) == 2 else None)

    assert told == [
        "<saved_profile>\nA\n</saved_profile>",
        None,
        "<saved_profile>\nB\n</saved_profile>",
        "<saved_profile>\nA\n</saved_profile>",
    ]


@pytest.mark.parametrize("stop", ["max_tokens", "refusal"])
async def test_a_stopped_answer_runs_nothing_and_is_not_kept(stop: str) -> None:
    claude = FakeClaude(answer(call("find_jobs", {}), stop=stop), answer(text("ok")))
    api = FakeApi()
    chat, thread = assistant(claude, api), uuid4()

    turn = await chat.send(thread, "find jobs", "")

    assert turn.reply and turn.jobs is None and api.requests == []
    await chat.send(thread, "again", "")
    assert [message["role"] for message in claude.requests[-1]["messages"]] == ["user", "user"]


async def test_tool_calls_per_message_are_capped() -> None:
    searches = [answer(call("find_jobs", {}, f"toolu_{n}")) for n in range(MAX_TOOL_ROUNDS)]
    claude = FakeClaude(*searches, answer(text("Enough.")))

    turn = await assistant(claude, FakeApi()).send(uuid4(), "search forever", "")

    assert turn.reply == "Enough."
    assert claude.requests[-2]["tool_choice"] == {"type": "auto"}
    assert claude.requests[-1]["tool_choice"] == {"type": "none"}


@pytest.mark.parametrize(("model", "fallbacks"), [(MODEL, "default"), ("claude-haiku-5-5", omit)])
async def test_the_request_fits_the_model(model: str, fallbacks: object) -> None:
    claude = FakeClaude(answer(text("hi")))

    await assistant(claude, FakeApi(), model).send(uuid4(), "hi", "")

    [request] = claude.requests
    assert request["model"] == model
    assert type(request["fallbacks"]) is type(fallbacks)
    assert not {"temperature", "top_p", "top_k", "thinking"} & request.keys()
    assert [tool["name"] for tool in request["tools"]] == [
        "find_jobs",
        "save_profile",
        "track_application",
    ]
    assert json.dumps(request["tools"])  # plain JSON, nothing the SDK would have to guess at


async def test_what_the_sdk_actually_sends() -> None:
    """The real SDK client with the network replaced: it must take our parameters and history."""
    replies = [
        answer(THINKING, call("find_jobs", {})),
        answer(text("Two.")),
    ]
    sent: list[httpx2.Request] = []

    def network(request: httpx2.Request) -> httpx2.Response:
        sent.append(request)
        return httpx2.Response(200, json=replies.pop(0).to_dict(mode="json"))

    sdk = AsyncAnthropic(
        api_key="test",
        base_url="https://claude.test",
        http_client=DefaultAsyncHttpxClient(transport=httpx2.MockTransport(network)),
    )
    http = httpx.AsyncClient(base_url="http://api", transport=httpx.MockTransport(FakeApi()))
    chat = Assistant(sdk, TalentClient(http, lambda: "token", CANDIDATE))

    turn = await chat.send(uuid4(), "find jobs", "Python")

    assert turn.reply == "Two." and len(turn.jobs or []) == 2
    first, second = (json.loads(request.content) for request in sent)
    assert first["model"] == MODEL and first["fallbacks"] == "default"
    assert first["output_config"] == {"effort": "medium"}
    assert "server-side-fallback-2026-07-01" in sent[0].headers["anthropic-beta"]
    assert not {"temperature", "top_p", "top_k", "thinking"} & first.keys()
    assert second["messages"][: len(first["messages"])] == first["messages"]
    assert second["messages"][1] == {
        "role": "assistant",
        "content": [THINKING, call("find_jobs", {})],
    }
    assert second["system"] == first["system"] and second["tools"] == first["tools"]


async def test_a_failed_request_can_be_tried_again() -> None:
    """No credit, overloaded, network down: the same conversation carries on afterwards."""
    claude = FakeClaude(
        RuntimeError("no credit"),
        answer(call("find_jobs", {})),
        answer(call("track_application", {"job_id": 7}, "toolu_2")),
        RuntimeError("network"),
        answer(text("Yes, it is recorded.")),
    )
    api = FakeApi()
    chat, thread = assistant(claude, api), uuid4()

    with pytest.raises(RuntimeError):
        await chat.send(thread, "jobs?", "")
    asked = await chat.send(thread, "jobs, please", "")
    assert asked.confirm is not None
    with pytest.raises(RuntimeError):
        await chat.decide(thread, True)  # recorded, then Claude could not be reached
    turn = await chat.send(thread, "did that work?", "")

    assert turn.reply == "Yes, it is recorded." and api.writes() == ["POST"]
    roles = [message["role"] for message in claude.requests[-1]["messages"]]
    assert roles == ["user", "user", "assistant", "user", "assistant", "user", "user"]
    assert claude.requests[-1]["messages"][-2]["content"][0]["type"] == "tool_result"
