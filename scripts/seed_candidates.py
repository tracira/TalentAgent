"""Synthetic candidates for the load tests, using only the standard library.

It runs on a load-test machine that has no virtualenv.

python3 scripts/seed_candidates.py --ids-only            the ids, as JSON, for k6
TA_JWT_SECRET=... python3 scripts/seed_candidates.py --url https://10.0.0.1 --insecure
"""

import argparse
import base64
import hashlib
import hmac
import json
import os
import random
import re
import ssl
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import UUID, uuid5

PROFILES = Path(__file__).resolve().parents[1] / "eval" / "profiles.jsonl"
NAMESPACE = UUID("6f0e3c1a-9b1d-4c55-8a53-2f0f0d9b7a10")
SUBJECT = "bench"  # owns every synthetic candidate; loadtest/k6 signs its tokens for it
COUNT = 5_000


def candidate_ids(count: int) -> list[str]:
    return [str(uuid5(NAMESPACE, str(i))) for i in range(count)]


def profile_texts(count: int) -> list[str]:
    """Profiles stitched from sentences of the evaluation profiles. The same every time."""
    lines = PROFILES.read_text().splitlines()
    sentences = [
        re.split(r"(?<=\.)\s+", json.loads(line)["text"]) for line in lines if line.strip()
    ]
    choose = random.Random(0)  # noqa: S311 - synthetic data
    out = []
    for i in range(count):
        first, second = choose.sample(sentences, 2)
        picked = [*choose.sample(first, min(2, len(first))), choose.choice(second)]
        out.append(" ".join([*picked, f"Profile {i}."]))
    return out


def token(secret: str, *, ttl_s: int = 3600) -> str:
    """An HS256 token as app/core/security.py expects it."""

    def encode(data: bytes) -> str:
        return base64.urlsafe_b64encode(data).rstrip(b"=").decode()

    now = int(time.time())
    claims = {
        "sub": SUBJECT,
        "iss": "talentagent",
        "aud": "talentagent-api",
        "iat": now,
        "exp": now + ttl_s,
    }
    header = {"alg": "HS256", "typ": "JWT"}
    body = f"{encode(json.dumps(header).encode())}.{encode(json.dumps(claims).encode())}"
    return f"{body}.{encode(hmac.new(secret.encode(), body.encode(), hashlib.sha256).digest())}"


def put_profiles(url: str, secret: str, count: int, *, insecure: bool) -> int:
    """How many were written; the ones already there are left alone by the API."""
    context = ssl.create_default_context()
    if insecure:  # the deployed stack signs its own certificate
        context.check_hostname, context.verify_mode = False, ssl.CERT_NONE
    headers = {"Authorization": f"Bearer {token(secret)}", "Content-Type": "application/json"}

    def put(pair: tuple[str, str]) -> bool:
        candidate, text = pair
        request = urllib.request.Request(  # noqa: S310 - the address is the operator's
            f"{url}/v1/candidates/{candidate}/profile",
            data=json.dumps({"profile_text": text}).encode(),
            headers=headers,
            method="PUT",
        )
        with urllib.request.urlopen(request, timeout=30, context=context) as response:  # noqa: S310
            return bool(json.load(response)["changed"])

    with ThreadPoolExecutor(max_workers=4) as pool:
        return sum(pool.map(put, zip(candidate_ids(count), profile_texts(count), strict=True)))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--count", type=int, default=COUNT)
    parser.add_argument("--ids-only", action="store_true", help="print the ids and stop")
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--insecure", action="store_true", help="accept any certificate")
    options = parser.parse_args()

    if options.ids_only:
        print(json.dumps(candidate_ids(options.count)))
        return 0
    secret = os.environ.get("TA_JWT_SECRET", "")
    if not secret:
        parser.error("TA_JWT_SECRET must be set to the server's secret")
    started = time.monotonic()
    written = put_profiles(options.url, secret, options.count, insecure=options.insecure)
    took = time.monotonic() - started
    there = options.count - written
    print(f"{written} profiles written, {there} already there, in {took:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
