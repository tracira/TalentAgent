"""Ranking metrics and a paired bootstrap. Pure functions.

`grades` is the list of judged grades (0-3) in the order a system returned the items.
`judged` is every grade given for that query, which fixes what the best order could score.
"""

import math
import random
from collections.abc import Sequence
from statistics import fmean

RELEVANT = 2  # grades from here up count as relevant for MRR, P@k and recall


def _dcg(grades: Sequence[int]) -> float:
    return sum((2**grade - 1) / math.log2(rank + 2) for rank, grade in enumerate(grades))


def ndcg(grades: Sequence[int], judged: Sequence[int], k: int = 10) -> float:
    ideal = _dcg(sorted(judged, reverse=True)[:k])
    return _dcg(grades[:k]) / ideal if ideal else 0.0


def reciprocal_rank(grades: Sequence[int]) -> float:
    return next((1 / rank for rank, g in enumerate(grades, start=1) if g >= RELEVANT), 0.0)


def precision(grades: Sequence[int], k: int = 10) -> float:
    return sum(g >= RELEVANT for g in grades[:k]) / k


def recall_at(grades: Sequence[int], judged: Sequence[int], k: int = 50) -> float:
    relevant = sum(g >= RELEVANT for g in judged)
    return sum(g >= RELEVANT for g in grades[:k]) / relevant if relevant else 0.0


def bootstrap_difference(
    system: Sequence[float],
    baseline: Sequence[float],
    *,
    samples: int = 10_000,
    seed: int = 0,
    confidence: float = 0.95,
) -> tuple[float, float, float]:
    """Mean of (system - baseline) over queries, with a percentile bootstrap interval.

    Paired: each resample draws queries, keeping both systems' scores for a query together.
    """
    if len(system) != len(baseline) or not system:
        raise ValueError("need one score per query from each system")
    differences = [a - b for a, b in zip(system, baseline, strict=True)]
    random_source = random.Random(seed)  # noqa: S311 - resampling, not security
    size = len(differences)
    means = sorted(fmean(random_source.choices(differences, k=size)) for _ in range(samples))
    tail = (1 - confidence) / 2
    low = means[int(tail * samples)]
    high = means[min(int((1 - tail) * samples), samples - 1)]
    return fmean(differences), low, high


def weighted_kappa(first: Sequence[int], second: Sequence[int], categories: int = 4) -> float:
    """Quadratic-weighted Cohen's kappa: agreement beyond chance on an ordinal scale."""
    if len(first) != len(second) or not first:
        raise ValueError("need two grades for every item")
    total = len(first)
    rows = [sum(g == c for g in first) for c in range(categories)]
    columns = [sum(g == c for g in second) for c in range(categories)]
    observed = sum((a - b) ** 2 for a, b in zip(first, second, strict=True)) / total
    expected = sum(
        rows[i] * columns[j] * (i - j) ** 2 for i in range(categories) for j in range(categories)
    ) / (total * total)
    return 1.0 - observed / expected if expected else 1.0
