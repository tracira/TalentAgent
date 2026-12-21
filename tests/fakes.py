import hashlib
from collections.abc import Sequence

import numpy as np
from numpy.typing import NDArray

from app.embeddings.spec import EMBEDDING_DIM
from app.ingest.clean import CleanJob


class FakeEncoder:
    """Deterministic unit vectors derived from the text. No model needed."""

    model_version = "fake@1"

    def __init__(self) -> None:
        self.texts_seen = 0

    def encode(self, texts: Sequence[str]) -> NDArray[np.float32]:
        self.texts_seen += len(texts)
        vectors = np.empty((len(texts), EMBEDDING_DIM), dtype=np.float32)
        for index, text in enumerate(texts):
            seed = int.from_bytes(hashlib.sha256(text.encode()).digest()[:8], "big")
            vector = np.random.default_rng(seed).standard_normal(EMBEDDING_DIM).astype(np.float32)
            vectors[index] = vector / np.linalg.norm(vector)
        return vectors


def make_jobs(count: int, *, start: int = 0) -> list[CleanJob]:
    return [
        CleanJob(
            external_id=f"test:{i}",
            title=f"Platform Engineer {i}",
            company=f"Company {i % 7}",
            location="Remote" if i % 2 == 0 else None,
            description=(
                f"Posting {i}. We are looking for an engineer with Python, PostgreSQL and Docker "
                "experience to join our team. You will design and run services that are used by "
                "customers every day, and you will work with the rest of the team to improve them."
            ),
            remote=i % 2 == 0,
        )
        for i in range(start, start + count)
    ]
