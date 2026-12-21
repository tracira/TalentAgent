"""Checks the real embedding model. Run `make model` first; CI sets TA_REQUIRE_MODEL=1."""

import os

import numpy as np
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.embeddings.encoder import OnnxEncoder
from app.embeddings.spec import DEFAULT_MODEL_DIR, EMBEDDING_DIM, MODEL_VERSION
from app.ingest.clean import CleanJob
from app.ingest.pipeline import ingest_jobs
from app.matching.skills import Vocabulary

pytestmark = pytest.mark.integration

BACKEND = "Senior backend engineer building Python APIs on PostgreSQL and AWS"
SERVER_SIDE = "Server-side software developer using Django, SQL databases and cloud services"
CHEF = "Pastry chef preparing breads, cakes and desserts for a busy bakery"


@pytest.fixture(scope="module")
def encoder() -> OnnxEncoder:
    if not (DEFAULT_MODEL_DIR / "model.onnx").is_file():
        if os.environ.get("TA_REQUIRE_MODEL") == "1":
            pytest.fail("embedding model is missing but TA_REQUIRE_MODEL=1")
        pytest.skip("embedding model not downloaded; run `make model`")
    return OnnxEncoder()


def test_vectors_are_unit_length_float32(encoder: OnnxEncoder) -> None:
    vectors = encoder.encode([BACKEND, CHEF])

    assert encoder.model_version == MODEL_VERSION
    assert vectors.shape == (2, EMBEDDING_DIM) and vectors.dtype == np.float32
    assert np.allclose(np.linalg.norm(vectors, axis=1), 1.0, atol=1e-5)


def test_related_texts_are_closer_than_unrelated(encoder: OnnxEncoder) -> None:
    backend, server_side, chef = encoder.encode([BACKEND, SERVER_SIDE, CHEF])

    assert backend @ server_side > backend @ chef + 0.1


def test_batching_does_not_change_the_result(encoder: OnnxEncoder) -> None:
    texts = [BACKEND, CHEF + " " + CHEF * 20, SERVER_SIDE]  # very different lengths

    together = encoder.encode(texts)
    alone = np.vstack([encoder.encode([text]) for text in texts])

    assert np.allclose(together, alone, atol=1e-4)


def test_text_longer_than_the_model_limit_is_truncated_not_rejected(encoder: OnnxEncoder) -> None:
    assert encoder.encode(["python " * 5000]).shape == (1, EMBEDDING_DIM)


async def test_end_to_end_nearest_neighbour(encoder: OnnxEncoder, engine: AsyncEngine) -> None:
    postings = {
        "backend": "Backend Engineer. Build REST APIs in Python with PostgreSQL, Docker and AWS.",
        "nurse": "Registered Nurse. Provide patient care on a hospital ward and manage medication.",
        "chef": "Pastry Chef. Prepare bread, cakes and desserts in a high-volume bakery kitchen.",
    }
    filler = " Join a friendly team that values learning, honest feedback and steady growth." * 2
    jobs = [
        CleanJob(f"model:{key}", body.split(".")[0], "Acme", None, body + filler, False)
        for key, body in postings.items()
    ]
    await ingest_jobs(engine, jobs, encoder, Vocabulary.load())
    query = encoder.encode(["Python developer working on web services and databases"])[0]
    literal = "[" + ",".join(str(x) for x in query.tolist()) + "]"

    async with engine.connect() as connection:
        nearest = await connection.scalar(
            text("SELECT external_id FROM jobs ORDER BY embedding <=> CAST(:q AS vector) LIMIT 1"),
            {"q": literal},
        )

    assert nearest == "model:backend"
