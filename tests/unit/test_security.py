from datetime import UTC, datetime, timedelta

import jwt
import pytest
from pydantic import SecretStr

from app.core.config import Settings
from app.core.security import create_token, decode_token, require_secret
from app.main import create_app

SECRET = "unit-test-secret-that-is-long-enough-000"  # noqa: S105 - test value
SETTINGS = Settings(environment="ci", jwt_secret=SecretStr(SECRET))


def signed(secret: str = SECRET, algorithm: str = "HS256", **overrides: object) -> str:
    claims: dict[str, object] = {
        "sub": "alice",
        "iss": SETTINGS.jwt_issuer,
        "aud": SETTINGS.jwt_audience,
        "exp": datetime.now(UTC) + timedelta(minutes=5),
    }
    claims |= overrides
    claims = {name: value for name, value in claims.items() if value is not None}
    return jwt.encode(claims, secret, algorithm=algorithm)


def test_round_trip() -> None:
    principal = decode_token(SETTINGS, create_token(SETTINGS, "alice"))
    admin = decode_token(SETTINGS, create_token(SETTINGS, "ops", admin=True))

    assert (principal.sub, principal.is_admin) == ("alice", False)
    assert (admin.sub, admin.is_admin) == ("ops", True)


@pytest.mark.parametrize(
    "token",
    [
        pytest.param(signed("another-secret-that-is-also-long-enough"), id="wrong key"),
        pytest.param(signed(algorithm="HS512", secret=SECRET * 2), id="other algorithm"),
        pytest.param(jwt.encode({"sub": "alice"}, None, algorithm="none"), id="unsigned"),
        pytest.param(signed(exp=datetime.now(UTC) - timedelta(seconds=1)), id="expired"),
        pytest.param(signed(exp=None), id="never expires"),
        pytest.param(signed(aud="someone-else"), id="wrong audience"),
        pytest.param(signed(iss="someone-else"), id="wrong issuer"),
        pytest.param(signed(sub=None), id="no subject"),
        pytest.param(signed(sub=""), id="empty subject"),
        pytest.param("not-a-token", id="garbage"),
    ],
)
def test_bad_tokens_are_rejected(token: str) -> None:
    with pytest.raises(jwt.InvalidTokenError):
        decode_token(SETTINGS, token)


@pytest.mark.parametrize("secret", [None, "", "short"])
def test_the_api_does_not_start_without_a_real_secret(secret: str | None) -> None:
    settings = Settings(environment="ci", jwt_secret=None if secret is None else SecretStr(secret))

    with pytest.raises(ValueError, match="TA_JWT_SECRET"):
        require_secret(settings)
    with pytest.raises(ValueError, match="TA_JWT_SECRET"):
        create_app(settings)
