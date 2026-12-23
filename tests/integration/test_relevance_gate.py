"""The CI regression gate: the current ranking defaults on the graded dev profiles.

The fixture holds job vectors, skills and grades, so this needs the model but no database. It
catches changes to the query text, the skill extractor, alpha and the rerank formula. It does
not catch changes to how jobs are embedded; after one of those, re-run the evaluation and
`evaluate.py gate`.
"""

import os

import pytest

from app.embeddings.encoder import OnnxEncoder
from app.embeddings.spec import DEFAULT_MODEL_DIR
from app.evaluation.dataset import gate_ndcg, load_gate
from app.matching.skills import Vocabulary

pytestmark = pytest.mark.integration

ALLOWED_DROP = 0.02


def test_dev_ndcg_has_not_dropped() -> None:
    if not (DEFAULT_MODEL_DIR / "model.onnx").is_file():
        if os.environ.get("TA_REQUIRE_MODEL") == "1":
            pytest.fail("embedding model is missing but TA_REQUIRE_MODEL=1")
        pytest.skip("embedding model not downloaded; run `make model`")
    fixture, baseline = load_gate()

    value = gate_ndcg(fixture, OnnxEncoder(), Vocabulary.load())

    assert value >= baseline - ALLOWED_DROP, f"dev NDCG@10 fell from {baseline:.4f} to {value:.4f}"
