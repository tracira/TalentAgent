import math

import pytest

from app.core.config import Settings
from app.embeddings.text import build_profile_text
from app.evaluation.dataset import load_config
from app.evaluation.metrics import (
    bootstrap_difference,
    ndcg,
    precision,
    recall_at,
    reciprocal_rank,
    weighted_kappa,
)


def test_ndcg_is_one_for_the_ideal_order_and_lower_otherwise() -> None:
    judged = [3, 2, 0, 1]

    assert ndcg([3, 2, 1, 0], judged) == pytest.approx(1.0)
    assert ndcg([0, 1, 2, 3], judged) < 0.7
    assert ndcg([2, 3], [3, 2], k=2) == pytest.approx(
        (3 + 7 / math.log2(3)) / (7 + 3 / math.log2(3))
    )
    assert ndcg([0, 0], [0, 0]) == 0.0


def test_relevance_counts_from_grade_two() -> None:
    assert reciprocal_rank([1, 0, 2, 3]) == pytest.approx(1 / 3)
    assert reciprocal_rank([1, 1]) == 0.0
    assert precision([3, 2, 1, 0], k=4) == 0.5
    assert recall_at([2, 0, 3], judged=[3, 2, 2, 0], k=2) == pytest.approx(1 / 3)


def test_bootstrap_interval_is_paired_and_reproducible() -> None:
    baseline = [0.2, 0.9, 0.5, 0.4] * 8
    system = [score + 0.1 for score in baseline]

    mean, low, high = bootstrap_difference(system, baseline, samples=500)

    # Every query gained 0.1, so pairing leaves no uncertainty.
    assert (mean, low, high) == pytest.approx((0.1, 0.1, 0.1))
    assert bootstrap_difference(baseline, system, samples=500)[2] < 0


def test_kappa_is_one_for_agreement_and_near_zero_for_noise() -> None:
    assert weighted_kappa([0, 1, 2, 3], [0, 1, 2, 3]) == pytest.approx(1.0)
    assert weighted_kappa([0, 0, 3, 3], [0, 3, 0, 3]) == pytest.approx(0.0)


def test_the_application_serves_the_configuration_chosen_on_dev() -> None:
    config = load_config()
    chosen = build_profile_text(
        "profile", ["SQL"], instruction=config.instruction, skills_line=config.skills_line
    )

    # The field default, so that a local TA_MATCH_ALPHA cannot make this pass or fail.
    assert Settings.model_fields["match_alpha"].default == config.alpha
    assert Settings.model_fields["match_seniority_beta"].default == config.seniority_beta
    assert build_profile_text("profile", ["SQL"]) == chosen
