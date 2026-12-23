"""Bearer tokens (JWT, HS256).

A token names a subject (`sub`). Candidates belong to the subject that created them; the
`role: admin` claim is what allows job postings to be written. Tokens are issued elsewhere:
`scripts/dev_token.py` makes them for local development.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated

import jwt
from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.core.config import Settings
from app.core.metrics import stage
from app.core.problems import ProblemError

ALGORITHM = "HS256"
MIN_SECRET_CHARS = 32  # RFC 7518: an HS256 key must be at least as long as the hash
ADMIN_ROLE = "admin"
MAX_SUBJECT_CHARS = 200

_bearer = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class Principal:
    sub: str
    is_admin: bool = False


def require_secret(settings: Settings) -> str:
    """The signing key, or a start-up error. The API must not run without one."""
    secret = settings.jwt_secret.get_secret_value() if settings.jwt_secret else ""
    if len(secret) < MIN_SECRET_CHARS:
        raise ValueError(
            f"TA_JWT_SECRET must be set to at least {MIN_SECRET_CHARS} characters; "
            "run `make secret` for local development"
        )
    return secret


def create_token(settings: Settings, sub: str, *, admin: bool = False, ttl_s: int = 3600) -> str:
    now = datetime.now(UTC)
    claims: dict[str, object] = {
        "sub": sub,
        "iss": settings.jwt_issuer,
        "aud": settings.jwt_audience,
        "iat": now,
        "exp": now + timedelta(seconds=ttl_s),
    }
    if admin:
        claims["role"] = ADMIN_ROLE
    return jwt.encode(claims, require_secret(settings), algorithm=ALGORITHM)


def decode_token(settings: Settings, token: str) -> Principal:
    """Raises jwt.InvalidTokenError for anything that is not a currently valid token."""
    claims = jwt.decode(
        token,
        require_secret(settings),
        algorithms=[ALGORITHM],  # never read the algorithm from the token itself
        issuer=settings.jwt_issuer,
        audience=settings.jwt_audience,
        options={"require": ["sub", "iss", "aud", "exp"]},
    )
    sub = claims["sub"]
    if not isinstance(sub, str) or not sub or len(sub) > MAX_SUBJECT_CHARS or "\x00" in sub:
        raise jwt.InvalidTokenError("bad subject")
    return Principal(sub=sub, is_admin=claims.get("role") == ADMIN_ROLE)


def _unauthorized(detail: str) -> ProblemError:
    return ProblemError(401, detail, headers={"WWW-Authenticate": "Bearer"})


async def current_principal(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> Principal:
    if credentials is None:
        raise _unauthorized("A bearer token is required.")
    with stage("auth"):
        try:
            return decode_token(request.app.state.settings, credentials.credentials)
        except jwt.InvalidTokenError:
            # The reason (expired, bad signature, ...) is not the caller's business.
            raise _unauthorized("The token is invalid or has expired.") from None


async def require_admin(
    principal: Annotated[Principal, Depends(current_principal)],
) -> Principal:
    if not principal.is_admin:
        raise ProblemError(403, "This operation needs the admin role.")
    return principal


CurrentPrincipal = Annotated[Principal, Depends(current_principal)]
AdminPrincipal = Annotated[Principal, Depends(require_admin)]
