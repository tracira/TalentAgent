"""Local development only: the signing secret, and tokens signed with it.

uv run python -I scripts/dev_token.py secret                 write TA_JWT_SECRET to .env, once
uv run python -I scripts/dev_token.py token --sub alice      print a token for alice
... token --sub ops --admin                                  a token that may write jobs
"""

import argparse
import os
import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.core.config import Settings  # noqa: E402
from app.core.security import create_token  # noqa: E402

KEY = "TA_JWT_SECRET"


def write_secret(env_file: Path) -> bool:
    """True when a secret was added; an existing one is never replaced."""
    lines = env_file.read_text().splitlines() if env_file.exists() else []
    if any(line.startswith(f"{KEY}=") and line.partition("=")[2].strip() for line in lines):
        return False
    lines = [line for line in lines if not line.startswith(f"{KEY}=")]
    lines.append(f"{KEY}={secrets.token_urlsafe(48)}")
    descriptor = os.open(env_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w") as handle:
        handle.write("\n".join(lines) + "\n")
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("secret")
    token = commands.add_parser("token")
    token.add_argument("--sub", required=True)
    token.add_argument("--admin", action="store_true")
    token.add_argument("--ttl", type=int, default=3600, help="seconds (default: 3600)")
    args = parser.parse_args()

    if args.command == "secret":
        added = write_secret(ROOT / ".env")
        print(f"{KEY} {'written to' if added else 'already set in'} .env")
        return 0
    settings = Settings(_env_file=ROOT / ".env")
    if settings.environment == "prod":
        raise SystemExit("this tool does not issue production tokens")
    print(create_token(settings, args.sub, admin=args.admin, ttl_s=args.ttl))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
