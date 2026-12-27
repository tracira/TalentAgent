import logging
import random
import re
import time
import uuid

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.logging import request_id_var
from app.core.metrics import observe_request
from app.core.problems import RETRY_AFTER_S, is_unavailable, problem_response

logger = logging.getLogger("app.request")

_VALID_REQUEST_ID = re.compile(r"[A-Za-z0-9._-]{1,64}")
SLOW_S = 0.1  # the latency objective: a slower request is always logged


class RequestContextMiddleware:
    """Assigns a request id, logs and times each request, and turns crashes into problems.

    Unexpected errors are handled here, not by Starlette's outermost handler, so the answer
    still carries the request id and the access log still sees the status.
    """

    def __init__(self, app: ASGIApp, *, sample: float = 1.0) -> None:
        """`sample` is the share of successful, fast GETs that are logged."""
        self.app = app
        self.sample = sample

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        incoming = dict(scope["headers"]).get(b"x-request-id", b"").decode("latin-1")
        request_id = incoming if _VALID_REQUEST_ID.fullmatch(incoming) else uuid.uuid4().hex
        token = request_id_var.set(request_id)
        started = time.perf_counter()
        status = 500
        response_started = False

        async def send_with_request_id(message: Message) -> None:
            nonlocal status, response_started
            if message["type"] == "http.response.start":
                response_started = True
                status = message["status"]
                MutableHeaders(scope=message).append("x-request-id", request_id)
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        except Exception as error:
            if response_started:
                raise
            logger.error("request failed", exc_info=True)
            if is_unavailable(error):
                response = problem_response(
                    503,
                    "The service is busy or a dependency is down. Try again.",
                    headers={"Retry-After": RETRY_AFTER_S},
                )
            else:
                response = problem_response(500)
            await response(scope, receive, send_with_request_id)
        finally:
            elapsed = time.perf_counter() - started
            # The route template ("/v1/candidates/{candidate_id}/matches"), not the path.
            route = getattr(scope.get("route"), "path", "unmatched")
            observe_request(route, scope["method"], status, elapsed)
            # The metrics above count every request. A line each, at a thousand a second, costs
            # CPU the requests need, so ordinary reads are sampled (TA_ACCESS_LOG_SAMPLE).
            if (
                status >= 400
                or scope["method"] != "GET"
                or elapsed >= SLOW_S
                or random.random() < self.sample  # noqa: S311 - which lines to keep, no secret
            ):
                logger.info(
                    "request",
                    extra={
                        "method": scope["method"],
                        "path": scope["path"],
                        "status": status,
                        "duration_ms": round(elapsed * 1000, 2),
                    },
                )
            request_id_var.reset(token)
