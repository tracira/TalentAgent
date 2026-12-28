"""The assistant's web page and the few endpoints it calls.

It has no sign-in of its own: it signs API tokens itself, like scripts/dev_token.py, so whoever
can reach it acts as one user and spends your Claude credit. It therefore answers only to local
host names, takes writes only as JSON, which another website cannot send here without a preflight
that fails, and refuses to run in production unless TA_ASSISTANT_PRIVATE says that nothing but
the machine's own loopback reaches the port, as deploy/compose.prod.yaml arranges.

    make run         # the API, on :8000
    make assistant   # this page, on http://127.0.0.1:8080

The profile form, the filters and the tracking buttons work without Claude. The chat box needs
a Claude sign-in: `ant auth login`, or ANTHROPIC_API_KEY in the environment or .env.
"""

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated
from uuid import NAMESPACE_URL, UUID, uuid5

import anthropic
import httpx
from anthropic import AsyncAnthropic
from fastapi import FastAPI, Query, Request, Response
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.api.schemas import MAX_PROFILE_CHARS, ApplicationOut, MatchesOut, ProfileIn, ProfileOut
from app.assistant.agent import MODEL, Assistant, Busy, Turn
from app.assistant.client import ApiError, TalentClient
from app.core.config import Settings
from app.core.security import create_token, require_secret

STATIC = Path(__file__).parent / "static"
LOCAL_HOSTS = ["127.0.0.1", "localhost"]
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; base-uri 'none'; frame-ancestors 'none'",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}
NO_SIGN_IN = (
    "Chat is off because Claude is not signed in. Sign in with “ant auth login”, or put "
    "ANTHROPIC_API_KEY in .env, then restart the assistant. Everything else works."
)


class AssistantSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="TA_ASSISTANT_", extra="ignore")

    api_url: str = "http://127.0.0.1:8000"
    sub: str = "web-demo"  # whose profile and applications the page works with
    model: str = MODEL  # TA_ASSISTANT_MODEL, for example claude-haiku-5-5 to spend less
    private: bool = False  # lets it start in production: see the top of this file
    # Read from .env too, which the SDK on its own does not do.
    anthropic_api_key: SecretStr | None = Field(None, validation_alias="ANTHROPIC_API_KEY")


class TrackIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_id: int = Field(ge=1, le=2**63 - 1)


class ChatIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    thread_id: UUID  # one conversation; the page makes a new one each time it loads
    message: str = Field(min_length=1, max_length=MAX_PROFILE_CHARS)
    profile: str = Field("", max_length=MAX_PROFILE_CHARS)  # the saved one, as the page has it


class ConfirmIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    thread_id: UUID
    approved: bool


class StatusOut(BaseModel):
    chat: bool  # whether free-form chat is available
    note: str | None  # why it is not
    candidate_id: UUID


def signed_in(claude: AsyncAnthropic) -> bool:
    return bool(claude.api_key or claude.auth_token or claude.credentials)


def candidate_for(sub: str) -> UUID:
    """The same person gets the same candidate after a restart."""
    return uuid5(NAMESPACE_URL, f"talentagent-assistant:{sub}")


def create_app(
    settings: Settings | None = None,
    assistant: AssistantSettings | None = None,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    claude: AsyncAnthropic | None = None,
) -> FastAPI:
    """`transport` and `claude` replace the network in tests."""
    settings = settings or Settings()
    assistant = assistant or AssistantSettings()
    if settings.environment == "prod" and not assistant.private:
        raise ValueError("the assistant page is for local use and signs its own tokens")
    require_secret(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with httpx.AsyncClient(
            base_url=assistant.api_url, timeout=30.0, transport=transport
        ) as http:
            app.state.client = TalentClient(
                http,
                lambda: create_token(settings, assistant.sub, ttl_s=60),
                candidate_for(assistant.sub),
            )
            key = assistant.anthropic_api_key
            model = claude or AsyncAnthropic(
                api_key=key.get_secret_value() if key else None, timeout=120.0
            )
            app.state.assistant = (
                Assistant(model, app.state.client, assistant.model) if signed_in(model) else None
            )
            yield

    app = FastAPI(title="TalentAgent assistant", lifespan=lifespan, docs_url=None, redoc_url=None)

    @app.middleware("http")
    async def guard(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        media_type = request.headers.get("content-type", "").split(";")[0].strip()
        if request.method not in ("GET", "HEAD") and media_type != "application/json":
            return JSONResponse({"detail": "Send JSON."}, status_code=415)
        response = await call_next(request)
        response.headers.update(SECURITY_HEADERS)
        return response

    app.add_middleware(TrustedHostMiddleware, allowed_hosts=LOCAL_HOSTS)

    @app.exception_handler(ApiError)
    async def api_error(request: Request, error: ApiError) -> JSONResponse:
        return JSONResponse({"detail": error.detail}, status_code=error.status)

    @app.exception_handler(Busy)
    async def busy(request: Request, error: Busy) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, status_code=409)

    @app.exception_handler(anthropic.APIError)
    async def claude_error(request: Request, error: anthropic.APIError) -> JSONResponse:
        if isinstance(error, anthropic.AuthenticationError):
            detail = "Claude did not accept the sign-in. Sign in again or check the key."
        elif isinstance(error, anthropic.APIConnectionError):
            detail = "Claude could not be reached. Check the network and try again."
        else:  # the API's own words: no credit, rate limit, overloaded, ...
            detail = f"Claude answered with an error: {error.message}"
        return JSONResponse({"detail": detail}, status_code=502)

    def assistant_of(request: Request) -> Assistant:
        found: Assistant | None = request.app.state.assistant
        if found is None:
            raise ApiError(503, NO_SIGN_IN)
        return found

    @app.get("/api/status")
    async def status(request: Request) -> StatusOut:
        client: TalentClient = request.app.state.client
        chat = request.app.state.assistant is not None
        return StatusOut(
            chat=chat, note=None if chat else NO_SIGN_IN, candidate_id=client.candidate_id
        )

    @app.post("/api/chat")
    async def chat(body: ChatIn, request: Request) -> Turn:
        return await assistant_of(request).send(body.thread_id, body.message, body.profile)

    @app.post("/api/chat/confirm")
    async def confirm(body: ConfirmIn, request: Request) -> Turn:
        return await assistant_of(request).decide(body.thread_id, body.approved)

    @app.put("/api/profile")
    async def save_profile(body: ProfileIn, request: Request) -> ProfileOut:
        client: TalentClient = request.app.state.client
        return await client.save_profile(body.profile_text)

    @app.get("/api/matches")
    async def matches(
        request: Request,
        limit: Annotated[int, Query(ge=1, le=50)] = 10,
        remote_only: bool = False,
        location: Annotated[str | None, Query(max_length=200)] = None,
    ) -> MatchesOut:
        client: TalentClient = request.app.state.client
        return await client.matches(limit=limit, remote_only=remote_only, location=location)

    @app.post("/api/applications")
    async def track(body: TrackIn, request: Request) -> ApplicationOut:
        client: TalentClient = request.app.state.client
        return await client.track_application(body.job_id)

    app.mount("/", StaticFiles(directory=STATIC, html=True))  # last: it catches every path
    return app
