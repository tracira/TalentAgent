"""The assistant's web server, with a stand-in for the TalentAgent API."""

import json
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import anthropic
import httpx
import httpx2
import pytest
from anthropic import AsyncAnthropic
from fastapi.testclient import TestClient

from app.assistant.web import AssistantSettings, candidate_for, create_app
from app.core.config import Settings
from app.core.security import decode_token

SETTINGS = Settings(jwt_secret="s" * 48)
CANDIDATE = candidate_for("alice")


class FakeApi:
    """Records what the assistant sends and answers with what a test sets."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.status = 200
        self.body: object = {}
        self.down = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("refused", request=request)
        self.requests.append(request)
        return httpx.Response(self.status, json=self.body)


@pytest.fixture
def api() -> FakeApi:
    return FakeApi()


def claude(*, signed_in: bool, create: Any = None) -> AsyncAnthropic:
    """Enough of the SDK client for the web server: a sign-in and one method."""
    fake = SimpleNamespace(
        api_key="test" if signed_in else None,
        auth_token=None,
        credentials=None,
        beta=SimpleNamespace(messages=SimpleNamespace(create=create)),
    )
    return cast(AsyncAnthropic, fake)


def serve(api: FakeApi, model: AsyncAnthropic) -> TestClient:
    app = create_app(
        SETTINGS,
        AssistantSettings(sub="alice"),
        transport=httpx.MockTransport(api),
        claude=model,
    )
    return TestClient(app, base_url="http://127.0.0.1")


@pytest.fixture
def web(api: FakeApi) -> Iterator[TestClient]:
    with serve(api, claude(signed_in=False)) as client:
        yield client


def test_profile_is_saved_as_the_local_user(api: FakeApi, web: TestClient) -> None:
    api.body = {
        "candidate_id": str(CANDIDATE),
        "profile_version": 1,
        "skills": ["python"],
        "changed": True,
    }

    response = web.put("/api/profile", json={"profile_text": "Python developer"})

    assert response.status_code == 200
    assert response.json()["skills"] == ["python"]
    sent = api.requests[0]
    assert sent.url.path == f"/v1/candidates/{CANDIDATE}/profile"
    token = sent.headers["authorization"].removeprefix("Bearer ")
    principal = decode_token(SETTINGS, token)
    assert (principal.sub, principal.is_admin) == ("alice", False)


def test_filters_are_passed_on_only_when_set(api: FakeApi, web: TestClient) -> None:
    api.body = {"candidate_id": str(CANDIDATE), "profile_version": 1, "matches": []}

    web.get("/api/matches")
    web.get("/api/matches", params={"limit": 5, "remote_only": "true", "location": "Chicago"})

    assert dict(api.requests[0].url.params) == {"limit": "10"}
    assert dict(api.requests[1].url.params) == {
        "limit": "5",
        "remote": "true",
        "location": "Chicago",
    }


def test_tracking_a_job_twice_sends_the_same_key(api: FakeApi, web: TestClient) -> None:
    api.body = {
        "id": "00000000-0000-0000-0000-000000000001",
        "candidate_id": str(CANDIDATE),
        "job_id": 7,
        "created_at": "2026-01-01T00:00:00Z",
    }

    assert web.post("/api/applications", json={"job_id": 7}).status_code == 200
    assert web.post("/api/applications", json={"job_id": 7}).status_code == 200

    keys = {request.headers["idempotency-key"] for request in api.requests}
    assert keys == {"assistant-7"}
    assert json.loads(api.requests[0].content) == {"candidate_id": str(CANDIDATE), "job_id": 7}


def test_what_the_api_refuses_reaches_the_page(api: FakeApi, web: TestClient) -> None:
    api.status, api.body = 409, {"detail": "This job is no longer open."}

    response = web.post("/api/applications", json={"job_id": 7})

    assert response.status_code == 409
    assert response.json() == {"detail": "This job is no longer open."}


def test_an_api_that_is_not_running_is_explained(api: FakeApi, web: TestClient) -> None:
    api.down = True

    response = web.get("/api/matches")

    assert response.status_code == 503
    assert "make run" in response.json()["detail"]


def test_other_host_names_are_refused(api: FakeApi, web: TestClient) -> None:
    # A name that another website has pointed at 127.0.0.1.
    response = web.get("/api/matches", headers={"Host": "attacker.example"})

    assert response.status_code == 400
    assert api.requests == []


def test_writes_must_be_json(api: FakeApi, web: TestClient) -> None:
    # What another website can send here without asking first: a form or plain text.
    response = web.post(
        "/api/applications", content='{"job_id": 7}', headers={"Content-Type": "text/plain"}
    )

    assert response.status_code == 415
    assert api.requests == []


def test_the_page_is_served_with_a_content_policy(web: TestClient) -> None:
    response = web.get("/")

    assert response.status_code == 200
    assert "TalentAgent" in response.text
    assert response.headers["content-security-policy"].startswith("default-src 'self'")


def test_without_a_sign_in_only_chat_is_off(web: TestClient) -> None:
    status = web.get("/api/status").json()
    chat = web.post("/api/chat", json={"thread_id": str(uuid4()), "message": "hi"})

    assert (status["chat"], status["candidate_id"]) == (False, str(CANDIDATE))
    assert "ant auth login" in status["note"]
    assert chat.status_code == 503 and chat.json()["detail"] == status["note"]


def test_a_failure_at_claude_is_explained(api: FakeApi) -> None:
    async def unreachable(**request: object) -> None:
        raise anthropic.APIConnectionError(request=httpx2.Request("POST", "https://claude.test"))

    with serve(api, claude(signed_in=True, create=unreachable)) as web:
        assert web.get("/api/status").json()["chat"] is True
        response = web.post("/api/chat", json={"thread_id": str(uuid4()), "message": "hi"})
        nothing = web.post("/api/chat/confirm", json={"thread_id": str(uuid4()), "approved": True})

    assert response.status_code == 502
    assert "could not be reached" in response.json()["detail"]
    assert nothing.status_code == 409


def test_it_does_not_start_in_production() -> None:
    production = Settings(
        environment="prod", database_url="postgresql+asyncpg://db/x", jwt_secret="s" * 48
    )

    with pytest.raises(ValueError, match="local use"):
        create_app(production)
    create_app(production, AssistantSettings(private=True))  # loopback only: allowed
