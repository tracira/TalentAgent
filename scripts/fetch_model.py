"""Download the pinned embedding model into models/ and verify its checksums.

uv run python -I scripts/fetch_model.py
"""

import hashlib
import os
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.embeddings.spec import (  # noqa: E402
    DEFAULT_MODEL_DIR,
    MODEL_FILES,
    MODEL_REPO,
    MODEL_REVISION,
)

CHUNK = 1 << 20


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def download(url: str, target: Path, sha256: str, size: int) -> None:
    partial = target.with_suffix(target.suffix + ".part")
    digest = hashlib.sha256()
    received = 0
    request = urllib.request.Request(url, headers={"User-Agent": "talentagent-fetch-model"})  # noqa: S310
    with urllib.request.urlopen(request, timeout=60) as response, partial.open("wb") as out:  # noqa: S310
        while chunk := response.read(CHUNK):
            out.write(chunk)
            digest.update(chunk)
            received += len(chunk)
            if received // CHUNK % 16 == 0:
                print(f"  {received / 1e6:.0f} / {size / 1e6:.0f} MB", flush=True)
    if received != size or digest.hexdigest() != sha256:
        partial.unlink()
        raise SystemExit(f"{target.name}: size or sha256 mismatch, download discarded")
    os.replace(partial, target)


def main() -> int:
    DEFAULT_MODEL_DIR.mkdir(parents=True, exist_ok=True)
    for name, (remote_path, sha256, size) in MODEL_FILES.items():
        target = DEFAULT_MODEL_DIR / name
        if target.is_file() and sha256_of(target) == sha256:
            print(f"{name}: already present and verified")
            continue
        print(f"{name}: downloading {size / 1e6:.1f} MB from {MODEL_REPO}@{MODEL_REVISION[:8]}")
        download(
            f"https://huggingface.co/{MODEL_REPO}/resolve/{MODEL_REVISION}/{remote_path}",
            target,
            sha256,
            size,
        )
        print(f"{name}: verified")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
