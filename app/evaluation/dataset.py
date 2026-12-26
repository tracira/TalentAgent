"""The committed evaluation data: profiles, grades, chosen settings, and the CI fixture."""

import csv
import json
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from statistics import fmean

import numpy as np
from numpy.typing import NDArray

from app.core.config import Settings
from app.embeddings.encoder import Encoder
from app.embeddings.text import build_profile_text
from app.evaluation import metrics
from app.matching.rerank import Recalled, Weights, collapse_roles, rerank, role_key
from app.matching.seniority import candidate_level
from app.matching.skills import Vocabulary

EVAL_DIR = Path(__file__).resolve().parents[2] / "eval"
JUDGE = "llm"


@dataclass(frozen=True)
class Profile:
    id: str
    split: str  # "dev", "test" or "holdout"
    role: str
    text: str


@dataclass(frozen=True)
class Config:
    """Chosen on dev. The application's defaults must match (tests/unit/test_evaluation.py).

    The field defaults are only the starting point that pooled the first dev run.
    """

    instruction: bool = True
    skills_line: bool = True
    alpha: float = 0.7  # served weight; 1.0 means no rerank
    rerank_alpha: float = 0.9  # best weight below 1, for the comparison table
    fts: tuple[str, int, bool] = ("profile", 1, False)  # query, normalization, cover density
    seniority_beta: float = 0.0  # served: taken off per step of level mismatch
    keyword_beta: float = 0.0  # the same rule for the keyword baseline, on its own scale


@dataclass(frozen=True)
class GradeRow:
    profile_id: str
    external_id: str
    grade: int
    company: str
    title: str

    @property
    def role(self) -> tuple[str, str]:
        return self.company.casefold(), " ".join(self.title.casefold().split())


def load_profiles() -> list[Profile]:
    lines = (EVAL_DIR / "profiles.jsonl").read_text().splitlines()
    return [Profile(**json.loads(line)) for line in lines if line.strip()]


def load_config() -> Config:
    data = json.loads((EVAL_DIR / "config.json").read_text())
    query, normalization, cover = data.pop("fts")
    return Config(fts=(query, normalization, cover), **data)


def save_config(config: Config) -> None:
    (EVAL_DIR / "config.json").write_text(json.dumps(asdict(config), indent=2) + "\n")


_FIELDS = ("profile_id", "external_id", "grade", "company", "title")


def load_grade_rows(split: str) -> list[GradeRow]:
    path = EVAL_DIR / "judgments" / f"{split}.tsv"
    if not path.is_file():
        return []
    with path.open(newline="") as handle:
        reader = csv.DictReader(handle, delimiter="\t", quoting=csv.QUOTE_NONE)
        return [
            GradeRow(r["profile_id"], r["external_id"], int(r["grade"]), r["company"], r["title"])
            for r in reader
        ]


def save_grades(split: str, rows: Sequence[GradeRow]) -> None:
    path = EVAL_DIR / "judgments" / f"{split}.tsv"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as handle:
        writer = csv.writer(
            handle, delimiter="\t", quoting=csv.QUOTE_NONE, lineterminator="\n", quotechar=None
        )
        writer.writerow(_FIELDS)
        for row in sorted(rows, key=lambda r: (r.profile_id, r.external_id)):
            writer.writerow([getattr(row, name) for name in _FIELDS])


def load_grades(split: str) -> dict[tuple[str, tuple[str, str]], int]:
    grades: dict[tuple[str, tuple[str, str]], int] = {}
    for row in load_grade_rows(split):
        key = (row.profile_id, row.role)
        if key in grades:
            raise ValueError(f"{split}: {row.profile_id} grades {row.role} twice")
        grades[key] = row.grade
    return grades


def save_spotcheck(rows: Sequence[tuple[str, str, int]]) -> None:
    lines = ["profile_id\texternal_id\tgrade"]
    lines += [f"{profile}\t{job}\t{grade}" for profile, job, grade in rows]
    (EVAL_DIR / "judgments" / "spotcheck.tsv").write_text("\n".join(lines) + "\n")


def agreement_summary() -> str | None:
    """How well a person's grades agree with the recorded ones; None if never checked."""
    path = EVAL_DIR / "judgments" / "spotcheck.tsv"
    if not path.is_file():
        return None
    recorded = {(r.profile_id, r.external_id): r.grade for r in load_grade_rows("test")}
    pairs = []
    for line in path.read_text().splitlines()[1:]:
        profile_id, external_id, grade = line.split("\t")
        pairs.append((recorded[profile_id, external_id], int(grade)))
    llm, person = [a for a, _ in pairs], [b for _, b in pairs]
    exact = fmean(a == b for a, b in pairs)
    near = fmean(abs(a - b) <= 1 for a, b in pairs)
    kappa = metrics.weighted_kappa(llm, person)
    return (
        f"人工复评 {len(pairs)} 条：完全一致 {exact:.0%}，相差不超过 1 分 {near:.0%}，"
        f"加权 kappa {kappa:.2f}。"
    )


# --- CI regression gate -------------------------------------------------------------------


@dataclass
class GateFixture:
    """The graded dev jobs without their text: enough to rank them again."""

    external_ids: list[str]
    titles: list[str]
    companies: list[str]
    skill_ids: list[tuple[int, ...]]
    vectors: NDArray[np.float16]
    weights: Weights


def save_gate(fixture: GateFixture, baseline: float) -> None:
    directory = EVAL_DIR / "fixtures"
    directory.mkdir(parents=True, exist_ok=True)
    skills = list(fixture.weights.by_skill)
    np.savez_compressed(
        directory / "dev_gate.npz",
        external_ids=np.array(fixture.external_ids),
        titles=np.array(fixture.titles),
        companies=np.array(fixture.companies),
        skill_counts=np.array([len(s) for s in fixture.skill_ids]),
        skill_ids=np.array([skill for row in fixture.skill_ids for skill in row]),
        vectors=fixture.vectors,
        weight_ids=np.array(skills),
        weight_values=np.array([fixture.weights.by_skill[s] for s in skills]),
        weight_default=np.array(fixture.weights.default),
    )
    (directory / "dev_gate.json").write_text(json.dumps({"ndcg_at_10": baseline}) + "\n")


def load_gate() -> tuple[GateFixture, float]:
    directory = EVAL_DIR / "fixtures"
    with np.load(directory / "dev_gate.npz", allow_pickle=False) as data:
        ends = np.cumsum(data["skill_counts"])
        flat = data["skill_ids"].tolist()
        fixture = GateFixture(
            external_ids=data["external_ids"].tolist(),
            titles=data["titles"].tolist(),
            companies=data["companies"].tolist(),
            skill_ids=[
                tuple(flat[end - n : end])
                for n, end in zip(data["skill_counts"], ends, strict=True)
            ],
            vectors=data["vectors"],
            weights=Weights(
                dict(zip(data["weight_ids"].tolist(), data["weight_values"].tolist(), strict=True)),
                float(data["weight_default"]),
            ),
        )
    baseline = json.loads((directory / "dev_gate.json").read_text())["ndcg_at_10"]
    return fixture, float(baseline)


def gate_ndcg(fixture: GateFixture, encoder: Encoder, vocab: Vocabulary) -> float:
    """Mean dev NDCG@10 of the application's current defaults over each profile's graded jobs."""
    settings = Settings()
    position = {external_id: i for i, external_id in enumerate(fixture.external_ids)}
    vectors = fixture.vectors.astype(np.float32)
    vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
    rows = load_grade_rows("dev")
    scores = []
    for profile in (p for p in load_profiles() if p.split == "dev"):
        judged = {r.external_id: r for r in rows if r.profile_id == profile.id}
        skills = vocab.extract(profile.text)
        query = encoder.encode([build_profile_text(profile.text, vocab.names(skills))])[0]
        candidates = []
        for external_id in judged:
            i = position[external_id]
            candidates.append(
                Recalled(
                    job_id=i,
                    external_id=external_id,
                    title=fixture.titles[i],
                    company=fixture.companies[i],
                    location=None,
                    remote=False,
                    url=None,
                    skill_ids=fixture.skill_ids[i],
                    similarity=float(vectors[i] @ query),
                )
            )
        ranked = collapse_roles(
            rerank(
                candidates,
                set(skills),
                fixture.weights,
                settings.match_alpha,
                level=candidate_level(profile.text),
                beta=settings.match_seniority_beta,
            )
        )
        by_role = {r.role: r.grade for r in judged.values()}
        got = [by_role[role_key(item.job)] for item in ranked]
        scores.append(metrics.ndcg(got, list(by_role.values())))
    return fmean(scores)
