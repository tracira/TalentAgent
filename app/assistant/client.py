"""The three things the assistant may do, each one call to the public API."""

from collections.abc import Callable
from typing import Any
from uuid import UUID

import httpx

from app.api.schemas import ApplicationOut, MatchesOut, ProfileOut


class ApiError(Exception):
    """The API said no, or could not be asked. `detail` is written for the person."""

    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


class TalentClient:
    """Acts for one candidate. `token` is called per request, so a token never goes stale."""

    def __init__(self, http: httpx.AsyncClient, token: Callable[[], str], candidate_id: UUID):
        self._http = http
        self._token = token
        self.candidate_id = candidate_id

    async def save_profile(self, profile_text: str) -> ProfileOut:
        response = await self._send(
            "PUT",
            f"/v1/candidates/{self.candidate_id}/profile",
            json={"profile_text": profile_text},
        )
        return ProfileOut.model_validate_json(response.content)

    async def matches(
        self, *, limit: int = 10, remote_only: bool = False, location: str | None = None
    ) -> MatchesOut:
        params: dict[str, Any] = {"limit": limit}
        if remote_only:  # leaving it out means "either"; remote=false would exclude remote jobs
            params["remote"] = "true"
        if location:
            params["location"] = location
        response = await self._send(
            "GET", f"/v1/candidates/{self.candidate_id}/matches", params=params
        )
        return MatchesOut.model_validate_json(response.content)

    async def track_application(self, job_id: int) -> ApplicationOut:
        """Records the application in TalentAgent. Nothing is sent to the employer.

        The key depends only on the job, so asking twice answers with the first record.
        """
        response = await self._send(
            "POST",
            "/v1/applications",
            json={"candidate_id": str(self.candidate_id), "job_id": job_id},
            headers={"Idempotency-Key": f"assistant-{job_id}"},
        )
        return ApplicationOut.model_validate_json(response.content)

    async def _send(
        self, method: str, path: str, *, headers: dict[str, str] | None = None, **kwargs: Any
    ) -> httpx.Response:
        headers = {"Authorization": f"Bearer {self._token()}", **(headers or {})}
        try:
            response = await self._http.request(method, path, headers=headers, **kwargs)
        except httpx.HTTPError:
            raise ApiError(
                503, "The TalentAgent API is not reachable. Start it with `make run`."
            ) from None
        if response.is_success:
            return response
        raise ApiError(response.status_code, _detail(response))


def _detail(response: httpx.Response) -> str:
    try:
        detail = response.json().get("detail")
    except (ValueError, AttributeError):  # not JSON, or not an object
        detail = None
    if isinstance(detail, str) and detail:
        return detail
    return f"The TalentAgent API answered {response.status_code}."
