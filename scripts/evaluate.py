"""Offline relevance evaluation (docs/adr/0003).

uv run python -I scripts/evaluate.py snapshot           freeze the open jobs to data/eval/
uv run python -I scripts/evaluate.py load               build database talent_eval from it
uv run python -I scripts/evaluate.py pool --split dev   list the jobs that still need a grade
uv run python -I scripts/evaluate.py grade --split dev --file grades.txt
uv run python -I scripts/evaluate.py tune               compare variants on dev, write config
uv run python -I scripts/evaluate.py report             frozen config on test -> report
uv run python -I scripts/evaluate.py holdout            the systems of eval/holdout.md -> report
uv run python -I scripts/evaluate.py spotcheck          100 graded pairs for a person to redo
uv run python -I scripts/evaluate.py agreement          person vs recorded grades
uv run python -I scripts/evaluate.py gate               rewrite the CI regression fixture

The job snapshot stays on this machine (the postings belong to the companies). Profiles,
grades, settings and reports are committed.
"""

import argparse
import asyncio
import csv
import hashlib
import json
import math
import os
import random
import re
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from statistics import NormalDist, fmean, stdev
from typing import Any

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import asyncpg  # noqa: E402
from sqlalchemy import text  # noqa: E402
from sqlalchemy.engine import make_url  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncEngine  # noqa: E402

from app.core.config import Settings  # noqa: E402
from app.db.session import create_engine  # noqa: E402
from app.embeddings.encoder import OnnxEncoder  # noqa: E402
from app.embeddings.text import build_profile_text  # noqa: E402
from app.evaluation import dataset, metrics  # noqa: E402
from app.ingest.clean import CleanJob  # noqa: E402
from app.ingest.pipeline import ingest_jobs  # noqa: E402
from app.matching.rerank import (  # noqa: E402
    Ranked,
    Recalled,
    collapse_roles,
    rerank,
    role_key,
    rrf_rerank,
)
from app.matching.retrieval import keyword_search, recall  # noqa: E402
from app.matching.seniority import candidate_level, job_level, seniority_gap  # noqa: E402
from app.matching.skills import Vocabulary  # noqa: E402
from app.matching.stats import load_weights  # noqa: E402

SNAPSHOT = ROOT / "data" / "eval" / "corpus.jsonl"
WORK = SNAPSHOT.parent
EVAL_DB = "talent_eval"
STATEMENT_TIMEOUT_MS = 120_000

# Cosine similarity varies about five times less than the overlap within one top-100, so the
# interesting weights for the overlap are small ones. 1.0 (no rerank) is the vector system.
ALPHAS = (0.99, 0.97, 0.95, 0.9, 0.8, 0.7, 0.6, 0.5)
QUERY_VARIANTS = tuple((i, s) for i in (True, False) for s in (True, False))
FTS_VARIANTS = tuple(
    (query, normalization, cover)
    for query in ("profile", "skills")
    for normalization in (0, 1, 2)
    for cover in (False, True)
)
SENIORITY_BETAS = (0.02, 0.04, 0.06, 0.08)
KEYWORD_BETAS = (0.05, 0.1, 0.2, 0.4)  # keyword scores are first scaled to 1 at the top
KEEP = 50  # results kept per system, for Recall@50
TIE = 0.02  # NDCG differences this small count as a tie


def vector_name(variant: tuple[bool, bool]) -> str:
    instruction, skills_line = variant
    return (
        f"instruction={'yes' if instruction else 'no'},skills_line={'yes' if skills_line else 'no'}"
    )


def fts_name(variant: tuple[str, int, bool]) -> str:
    query, normalization, cover = variant
    return f"query={query},norm={normalization},{'ts_rank_cd' if cover else 'ts_rank'}"


def eval_url() -> str:
    url = make_url(Settings().database_url).set(database=EVAL_DB)
    return url.render_as_string(hide_password=False)


def eval_engine() -> AsyncEngine:
    return create_engine(
        Settings(database_url=eval_url()), statement_timeout_ms=STATEMENT_TIMEOUT_MS
    )


# --- corpus -------------------------------------------------------------------------------


async def snapshot() -> None:
    engine = create_engine(Settings(), statement_timeout_ms=STATEMENT_TIMEOUT_MS)
    query = text(
        "SELECT external_id, title, company, location, remote, description, url "
        "FROM jobs WHERE status = 'open' ORDER BY external_id"
    )
    async with engine.connect() as connection:
        rows = (await connection.execute(query)).mappings().all()
    await engine.dispose()
    WORK.mkdir(parents=True, exist_ok=True)
    SNAPSHOT.write_text("".join(json.dumps(dict(row), ensure_ascii=False) + "\n" for row in rows))
    print(f"{len(rows)} jobs -> {SNAPSHOT.relative_to(ROOT)}  sha256 {corpus_hash()[:16]}")


def corpus_hash() -> str:
    return hashlib.sha256(SNAPSHOT.read_bytes()).hexdigest()


def read_snapshot() -> list[dict[str, Any]]:
    if not SNAPSHOT.is_file():
        raise SystemExit("no snapshot; run `evaluate.py snapshot` first")
    return [json.loads(line) for line in SNAPSHOT.read_text().splitlines()]


async def create_database(name: str) -> None:
    base = make_url(Settings().database_url)
    dsn = base.set(database="postgres", drivername="postgresql").render_as_string(
        hide_password=False
    )
    connection = await asyncpg.connect(dsn)
    try:
        if not await connection.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", name):
            await connection.execute(f'CREATE DATABASE "{name}"')
    finally:
        await connection.close()


def migrate(url: str) -> None:
    subprocess.run(  # noqa: S603 - fixed argv, no shell
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=ROOT,
        env={**os.environ, "TA_DATABASE_URL": url},
        check=True,
        capture_output=True,
    )


async def load() -> None:
    jobs = [
        CleanJob(
            row["external_id"],
            row["title"],
            row["company"],
            row["location"],
            row["description"],
            row["remote"],
            row["url"],
        )
        for row in read_snapshot()
    ]
    await create_database(EVAL_DB)
    migrate(eval_url())
    engine = eval_engine()
    report = await ingest_jobs(engine, jobs, OnnxEncoder(), Vocabulary.load())
    async with engine.begin() as connection:
        # Exactly the snapshot is open, even if an earlier one was loaded here.
        await connection.execute(
            text(
                "UPDATE jobs SET status = CASE WHEN external_id = ANY(CAST(:ids AS text[])) "
                "THEN 'open' ELSE 'closed' END"
            ),
            {"ids": [job.external_id for job in jobs]},
        )
    await engine.dispose()
    print(f"{EVAL_DB}: {len(jobs)} open jobs ({report.embedded} embedded, {report.seconds}s)")


# --- running the systems -------------------------------------------------------------------


@dataclass
class Run:
    """What every system returned for every profile of one split."""

    profiles: list[dataset.Profile]
    results: dict[str, dict[str, list[Recalled]]]  # system -> profile id -> best first


def _jobs(ranked: Sequence[Ranked]) -> list[Recalled]:
    return [item.job for item in collapse_roles(ranked)[:KEEP]]


async def run_systems(split: str) -> Run:
    profiles = [p for p in dataset.load_profiles() if p.split == split]
    encoder, vocab, settings = OnnxEncoder(), Vocabulary.load(), Settings()
    results: dict[str, dict[str, list[Recalled]]] = {}

    def keep(system: str, profile: dataset.Profile, jobs: list[Recalled]) -> None:
        results.setdefault(system, {})[profile.id] = jobs

    engine = eval_engine()
    async with engine.connect() as connection, connection.begin():
        weights = await load_weights(connection)
        for profile in profiles:
            skills = vocab.extract(profile.text)
            names = vocab.names(skills)

            for fts_variant in FTS_VARIANTS:
                query, normalization, cover = fts_variant
                found = await keyword_search(
                    connection,
                    profile.text if query == "profile" else " ".join(names),
                    limit=KEEP * 4,  # enough to still have KEEP after collapsing
                    normalization=normalization,
                    cover_density=cover,
                )
                ranked = [Ranked(job, job.similarity, (), ()) for job in found]
                keep(f"fts[{fts_name(fts_variant)}]", profile, _jobs(ranked))

            for variant in QUERY_VARIANTS:
                instruction, skills_line = variant
                query_text = build_profile_text(
                    profile.text, names, instruction=instruction, skills_line=skills_line
                )
                recalled = await recall(
                    connection,
                    encoder.encode([query_text])[0],
                    encoder.model_version,
                    limit=settings.match_recall_size,
                    ef_search=settings.hnsw_ef_search,
                )
                name = vector_name(variant)
                have = set(skills)
                keep(f"vector[{name}]", profile, _jobs(rerank(recalled, have, weights, 1.0)))
                keep(f"rrf[{name}]", profile, _jobs(rrf_rerank(recalled, have, weights)))
                for alpha in ALPHAS:
                    keep(
                        f"hybrid[{name},alpha={alpha}]",
                        profile,
                        _jobs(rerank(recalled, have, weights, alpha)),
                    )
    await engine.dispose()
    return Run(profiles, results)


async def run_with_levels(
    split: str,
    config: dataset.Config,
    betas: Sequence[float],
    keyword_betas: Sequence[float],
) -> Run:
    """The served ranking and the keyword baseline, each also marking down level mismatches.

    Both get the same rule, so that a difference between them is not the rule's doing.
    """
    profiles = [p for p in dataset.load_profiles() if p.split == split]
    encoder, vocab, settings = OnnxEncoder(), Vocabulary.load(), Settings()
    results: dict[str, dict[str, list[Recalled]]] = {}

    def keep(system: str, profile: dataset.Profile, jobs: list[Recalled]) -> None:
        results.setdefault(system, {})[profile.id] = jobs

    engine = eval_engine()
    async with engine.connect() as connection, connection.begin():
        weights = await load_weights(connection)
        for profile in profiles:
            skills = vocab.extract(profile.text)
            level = candidate_level(profile.text)
            query_text = build_profile_text(
                profile.text,
                vocab.names(skills),
                instruction=config.instruction,
                skills_line=config.skills_line,
            )
            recalled = await recall(
                connection,
                encoder.encode([query_text])[0],
                encoder.model_version,
                limit=settings.match_recall_size,
                ef_search=settings.hnsw_ef_search,
            )
            for beta in (0.0, *betas):
                ranked = rerank(
                    recalled, set(skills), weights, config.alpha, level=level, beta=beta
                )
                keep(f"semantic[beta={beta}]", profile, _jobs(ranked))

            query, normalization, cover = config.fts
            found = await keyword_search(
                connection,
                profile.text if query == "profile" else " ".join(vocab.names(skills)),
                limit=KEEP * 4,
                normalization=normalization,
                cover_density=cover,
            )
            top = max((job.similarity for job in found), default=1.0) or 1.0
            for beta in (0.0, *keyword_betas):
                ranked = sorted(
                    (
                        Ranked(
                            job,
                            job.similarity / top
                            - beta * seniority_gap(level, job_level(job.title)),
                            (),
                            (),
                        )
                        for job in found
                    ),
                    key=lambda r: (-r.score, r.job.job_id),
                )
                keep(f"keyword[beta={beta}]", profile, _jobs(ranked))
    await engine.dispose()
    return Run(profiles, results)


def holdout_systems(config: dataset.Config) -> dict[str, str]:
    """Label -> system name, as fixed in eval/holdout.md before the profiles were scored."""
    return {
        "V0 keyword": "keyword[beta=0.0]",
        "V0s keyword + level rule": f"keyword[beta={config.keyword_beta}]",
        "V2 semantic, as served before": "semantic[beta=0.0]",
        "V3 semantic + level rule": f"semantic[beta={config.seniority_beta}]",
    }


def frozen_systems(config: dataset.Config) -> dict[str, str]:
    """Label -> system name for the configuration chosen on dev."""
    name = vector_name((config.instruction, config.skills_line))
    return {
        "V0 keyword (FTS)": f"fts[{fts_name(config.fts)}]",
        "V1 vector": f"vector[{name}]",
        "V2 vector + skill rerank": f"hybrid[{name},alpha={config.rerank_alpha}]",
        "V2b vector + skill RRF": f"rrf[{name}]",
    }


# --- grading ------------------------------------------------------------------------------

_YEARS = re.compile(r"(\d{1,2})\s*(?:\+|(?:-|–|to)\s*\d{1,2})?\s*\+?\s*years", re.IGNORECASE)


async def pool(split: str) -> None:
    """Write the top results not yet graded, shuffled and with no hint of who returned them."""
    if split == "holdout":
        config = dataset.load_config()
        run = await run_with_levels(split, config, (config.seniority_beta,), (config.keyword_beta,))
        depth = {name: 10 for name in holdout_systems(config).values()}
    elif split == "test":
        run = await run_systems(split)
        systems = frozen_systems(dataset.load_config()).values()
        depth = {name: 20 for name in systems}
    else:
        run = await run_systems(split)
        config = dataset.Config()  # the defaults stand for "the three main systems" here
        main = set(frozen_systems(config).values())
        depth = {name: (20 if name in main else 10) for name in run.results}
        levels = await run_with_levels(split, dataset.load_config(), SENIORITY_BETAS, KEYWORD_BETAS)
        run.results.update(levels.results)
        depth |= {name: 10 for name in levels.results}

    grades = dataset.load_grades(split)
    descriptions = {row["external_id"]: row["description"] for row in read_snapshot()}
    blocks: list[str] = []
    mapping: dict[str, list[dict[str, str]]] = {}
    for profile in run.profiles:
        found: dict[tuple[str, str], Recalled] = {}
        for system, top in depth.items():
            for job in run.results[system][profile.id][:top]:
                found.setdefault(role_key(job), job)
        todo = [job for key, job in found.items() if (profile.id, key) not in grades]
        if not todo:
            continue
        todo.sort(key=lambda j: j.external_id)
        random.Random(f"{split}:{profile.id}").shuffle(todo)  # noqa: S311 - blinding order
        lines = [f"== {profile.id} ==", profile.text]
        for number, job in enumerate(todo, start=1):
            years = _YEARS.search(descriptions[job.external_id])
            need = f"{years.group(1)}y+" if years else "-"
            lines.append(f"{number}|{job.title}|{job.company}|{need}")
        blocks.append("\n".join(lines))
        mapping[profile.id] = [
            {"external_id": j.external_id, "company": j.company, "title": j.title} for j in todo
        ]

    WORK.mkdir(parents=True, exist_ok=True)
    (WORK / f"pool_{split}.txt").write_text("\n\n".join(blocks) + "\n")
    (WORK / f"pool_{split}.json").write_text(json.dumps(mapping, ensure_ascii=False))
    total = sum(len(items) for items in mapping.values())
    print(
        f"{split}: {total} jobs to grade for {len(mapping)} profiles -> data/eval/pool_{split}.txt"
    )


def grade(split: str, file: Path) -> None:
    """Lines like `p01 3=1,4 2=2,9 1=5`; numbers not listed are graded 0."""
    mapping = json.loads((WORK / f"pool_{split}.json").read_text())
    recorded = dataset.load_grade_rows(split)
    added = 0
    for line in file.read_text().splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        profile_id, *groups = line.split()
        items = mapping[profile_id]
        given: dict[int, int] = {}
        for group in groups:
            value, _, numbers = group.partition("=")
            if value not in {"1", "2", "3"}:
                raise SystemExit(f"{profile_id}: grade {value!r} is not 1, 2 or 3")
            for number in map(int, numbers.split(",")):
                if not 1 <= number <= len(items) or number in given:
                    raise SystemExit(f"{profile_id}: bad or repeated item number {number}")
                given[number] = int(value)
        for number, item in enumerate(items, start=1):
            recorded.append(dataset.GradeRow(profile_id, grade=given.get(number, 0), **item))
            added += 1
    dataset.save_grades(split, recorded)
    print(f"{split}: recorded {added} grades, {len(recorded)} in total")


# --- scoring ------------------------------------------------------------------------------


@dataclass
class Scores:
    ndcg: list[float]
    mrr: list[float]
    precision: list[float]
    recall: list[float]

    def row(self) -> str:
        values = (self.ndcg, self.mrr, self.precision, self.recall)
        return " | ".join(f"{fmean(v):.3f}" for v in values)


def score(run: Run, system: str, grades: dict[tuple[str, tuple[str, str]], int]) -> Scores:
    scores = Scores([], [], [], [])
    for profile in run.profiles:
        judged = [g for (pid, _), g in grades.items() if pid == profile.id]
        found = run.results[system][profile.id]
        unjudged = [j for j in found[:10] if (profile.id, role_key(j)) not in grades]
        if unjudged:
            raise SystemExit(
                f"{system}: {len(unjudged)} ungraded jobs in the top 10 of {profile.id}; "
                "run `pool` and `grade` again"
            )
        got = [grades.get((profile.id, role_key(j)), 0) for j in found]
        scores.ndcg.append(metrics.ndcg(got, judged))
        scores.mrr.append(metrics.reciprocal_rank(got))
        scores.precision.append(metrics.precision(got))
        scores.recall.append(metrics.recall_at(got, judged))
    return scores


HEADER = "| system | NDCG@10 | MRR | P@10 | Recall@50 |\n|---|---|---|---|---|"


async def tune() -> None:
    run = await run_systems("dev")
    grades = dataset.load_grades("dev")
    scores = {name: score(run, name, grades) for name in run.results}

    def best(prefix: str) -> str:
        names = [n for n in scores if n.startswith(prefix)]
        return max(names, key=lambda n: (fmean(scores[n].ndcg), n))

    fts = next(v for v in FTS_VARIANTS if f"fts[{fts_name(v)}]" == best("fts["))

    # What gets served: the best query template with the best weight, no rerank included.
    def ndcg_of(name: str) -> float:
        return fmean(scores[name].ndcg)

    def hybrid_name(variant: tuple[bool, bool], alpha: float) -> str:
        return f"hybrid[{vector_name(variant)},alpha={alpha}]"

    choices = {(v, 1.0): ndcg_of(f"vector[{vector_name(v)}]") for v in QUERY_VARIANTS}
    choices |= {(v, a): ndcg_of(hybrid_name(v, a)) for v in QUERY_VARIANTS for a in ALPHAS}
    # On a tie the simpler system (higher alpha) wins.
    variant, alpha = max(choices, key=lambda c: (choices[c], c[1]))
    rerank_alpha = max(ALPHAS, key=lambda a: (choices[variant, a], a))
    config = dataset.Config(
        instruction=variant[0],
        skills_line=variant[1],
        alpha=alpha,
        rerank_alpha=rerank_alpha,
        fts=fts,
    )
    levels = await run_with_levels("dev", config, SENIORITY_BETAS, KEYWORD_BETAS)

    def best_beta(system: str, betas: Sequence[float]) -> float:
        values = {
            b: fmean(score(levels, f"{system}[beta={b}]", grades).ndcg) for b in (0.0, *betas)
        }
        for b, value in values.items():
            print(f"  {system} beta={b}: NDCG@10 {value:.3f}")
        # On a tie the weaker rule wins.
        return max(values, key=lambda b: (values[b], -b))

    config = replace(
        config,
        seniority_beta=best_beta("semantic", SENIORITY_BETAS),
        keyword_beta=best_beta("keyword", KEYWORD_BETAS),
    )
    dataset.save_config(config)

    print(HEADER)
    for name in sorted(scores, key=lambda n: -fmean(scores[n].ndcg)):
        print(f"| {name} | {scores[name].row()} |")
    print(f"\nchosen: {config}")


def per_profile(profiles: Sequence[dataset.Profile], system: Scores, baseline: Scores) -> str:
    """How the mean difference is spread over the profiles, and what sample it would take."""
    differences = [a - b for a, b in zip(system.ndcg, baseline.ndcg, strict=True)]
    mean, spread = fmean(differences), stdev(differences)
    wins = sum(d > TIE for d in differences)
    losses = sum(d < -TIE for d in differences)
    worst = sorted(zip(differences, profiles, strict=True), key=lambda pair: pair[0])[:5]
    lines = [
        f"按画像看：赢 {wins} 份，输 {losses} 份，平 {len(differences) - wins - losses} 份"
        f"（差 {TIE} 以内算平）。差值的标准差 {spread:.2f}。",
        "",
        "输得最多的几份（只作说明，没有据此改任何参数）："
        + "、".join(f"{p.id} {p.role} {d:+.2f}" for d, p in worst)
        + "。",
    ]
    if mean > 0:
        # Sample size for a two-sided 95% interval that excludes zero 80% of the time.
        z = NormalDist().inv_cdf(0.975) + NormalDist().inv_cdf(0.8)
        lines += [
            "",
            f"如果真实差距就是 {mean:+.3f}，要有 80% 的把握让区间不跨 0，"
            f"大约需要 {math.ceil((z * spread / mean) ** 2)} 份 test 画像。",
        ]
    return "\n".join(lines)


async def report() -> None:
    config = dataset.load_config()
    tables: list[str] = []
    test_scores: dict[str, Scores] = {}
    test_profiles: list[dataset.Profile] = []
    counts: dict[str, int] = {}
    for split in ("dev", "test"):
        run = await run_systems(split)
        grades = dataset.load_grades(split)
        counts[split] = len(grades)
        rows = [HEADER]
        for label, system in frozen_systems(config).items():
            result = score(run, system, grades)
            rows.append(f"| {label} | {result.row()} |")
            if split == "test":
                test_scores[label] = result
                test_profiles = run.profiles
        title = (
            "dev（30 份画像，用来选参数，数字偏乐观）"
            if split == "dev"
            else "test（30 份画像，G1 看这张表）"
        )
        tables.append(f"### {title}\n\n" + "\n".join(rows))

    served = "V1 vector" if config.alpha == 1.0 else "V2 vector + skill rerank"
    comparisons = [
        ("V2 vector + skill rerank", "V0 keyword (FTS)"),
        ("V1 vector", "V0 keyword (FTS)"),
        ("V2 vector + skill rerank", "V1 vector"),
        ("V2b vector + skill RRF", "V1 vector"),
    ]
    rows = ["| NDCG@10 之差（test） | 均值 | 95% CI | CI 跨 0？ |", "|---|---|---|---|"]
    g1 = vector_beats_fts = False
    for system, baseline in comparisons:
        mean, low, high = metrics.bootstrap_difference(
            test_scores[system].ndcg, test_scores[baseline].ndcg
        )
        crosses = low <= 0 <= high
        rows.append(
            f"| {system} − {baseline} | {mean:+.3f} | [{low:+.3f}, {high:+.3f}] | "
            f"{'是' if crosses else '否'} |"
        )
        if (system, baseline) == (served, "V0 keyword (FTS)"):
            g1 = low > 0
        if (system, baseline) == ("V1 vector", "V0 keyword (FTS)"):
            vector_beats_fts = low > 0

    breakdown = per_profile(test_profiles, test_scores[served], test_scores["V0 keyword (FTS)"])
    spot = dataset.agreement_summary()
    checked = spot is not None
    if not g1:
        verdict = f"**未达成**：{served} 相对 FTS 的置信区间没有整体高于 0。"
    elif checked:
        verdict = "**达成**（评分经过人工抽检，一致率见下）。"
    else:
        verdict = (
            "**初步达成，未最终确认**：置信区间整体高于 0，但评分全部由 LLM 给出，人工抽检还没做。"
        )

    if vector_beats_fts and not g1:
        verdict += (
            "\n\n纯向量（V1）相对 FTS 的区间没有跨 0，但线上配置是按 dev 选的 V2。"
            "看过 test 之后改用 V1 再宣布达标，等于用 test 挑系统，所以结论仍按 V2 记。"
        )

    document = f"""# 相关性评测（G1）

由 `scripts/evaluate.py report` 生成，不要手改。

## 结论

G1（test 集 NDCG@10 高于 FTS baseline，bootstrap 95% CI 不跨 0）：{verdict}

线上默认用的是 **{served}**（alpha = {config.alpha}），按 dev 的 NDCG@10 选。

## 结果

{tables[1]}

{chr(10).join(rows)}

{breakdown}

{tables[0]}

## 怎么测的

- 职位：{len(read_snapshot())} 个在招职位的快照（6 家公司，sha256 `{corpus_hash()[:16]}`），只存在本机 `data/eval/`。
- 画像：60 份合成画像（`eval/profiles.jsonl`），dev / test 各 30。没有真实个人简历。
- 同一公司同一职位名的多地招聘只算一条（所有系统一样处理）。
- Pooling：各系统结果合并后打乱顺序再打分，打分时看不到是哪个系统返回的。test 是各系统 top-20 的并集。
- 评分标准：`eval/rubric.md`。共 {counts["dev"]} 条 dev 评分、{counts["test"]} 条 test 评分（`eval/judgments/`）。
- 参数（`eval/config.json`）只在 dev 上选：查询指令 {"有" if config.instruction else "无"}、技能行 {"有" if config.skills_line else "无"}、alpha = {config.alpha}（消融里的 V2 用 {config.rerank_alpha}）、FTS 用 `{fts_name(config.fts)}`。FTS 和向量系统一样在 dev 上挑了最好的写法。
- 置信区间：按画像做配对 bootstrap，10000 次，种子固定。
- 相关 = 评分 ≥ 2（MRR、P@10、Recall@50）。NDCG 的增益是 2^分 − 1。

## 人工抽检

{spot or "还没做。运行 `uv run python -I scripts/evaluate.py spotcheck`，在 `data/eval/spotcheck.csv` 里填 `your_grade`，再运行 `... agreement` 和 `... report`。"}

## 局限

- 评分者是 LLM（Claude），排序代码也是在 Claude 协助下写的；盲打分只能减少、不能消除这种偏差。
- 打分时只看职位名、公司和年限要求，没有读职位全文。
- 画像是合成的，写法比真实简历整齐。
- 语料只有 6 家科技公司，结论不能推广到 20K 规模的混合职位。
- Recall@50 是下界：top-20 之外的结果没打分，按不相关算。
- FTS baseline 是 Postgres `ts_rank`，没有 IDF；BM25 会是更强的关键词基线，没有比。
- 这批 test 已经看过结果（ANN 的 `ef_search` 从 100 改到 200 后还重跑过一次，依据是召回率，结论没变）。以后改了检索或排序，要用一批新的、事先冻结的画像来验证；在这批 test 上反复调到显著不算数。
"""  # noqa: E501 - report prose
    path = ROOT / "eval" / "reports" / "relevance.md"
    path.write_text(document)
    print(f"wrote {path.relative_to(ROOT)}")
    print(tables[1])
    print("\n".join(rows))


# --- held-out profiles --------------------------------------------------------------------


async def holdout() -> None:
    """Score the systems of eval/holdout.md on the held-out profiles and write the report."""
    config = dataset.load_config()
    run = await run_with_levels("holdout", config, (config.seniority_beta,), (config.keyword_beta,))
    grades = dataset.load_grades("holdout")
    scores = {
        label: score(run, system, grades) for label, system in holdout_systems(config).items()
    }
    table = ["| system | NDCG@10 | MRR | P@10 |", "|---|---|---|---|"]
    for label, result in scores.items():
        values = (result.ndcg, result.mrr, result.precision)
        table.append(f"| {label} | " + " | ".join(f"{fmean(v):.3f}" for v in values) + " |")

    new, rule, old = (
        "V3 semantic + level rule",
        "V0s keyword + level rule",
        "V2 semantic, as served before",
    )
    comparisons = [(new, rule), (new, "V0 keyword"), (new, old), (old, "V0 keyword")]
    rows = ["| NDCG@10 之差 | 均值 | 95% CI | CI 跨 0？ |", "|---|---|---|---|"]
    for system, baseline in comparisons:
        mean, low, high = metrics.bootstrap_difference(scores[system].ndcg, scores[baseline].ndcg)
        rows.append(
            f"| {system} − {baseline} | {mean:+.3f} | [{low:+.3f}, {high:+.3f}] | "
            f"{'是' if low <= 0 <= high else '否'} |"
        )
    primary = metrics.bootstrap_difference(scores[new].ndcg, scores[rule].ndcg)

    breakdown = per_profile(run.profiles, scores[new], scores[rule])
    document = f"""# 留出画像上的结果

由 `scripts/evaluate.py holdout` 生成，不要手改。方案、对照和指标在打分前写在
[eval/holdout.md](../holdout.md) 里。

**主要结论：语义匹配加职级规则比同样加了规则的关键词搜索高 {primary[0]:+.3f}
（95% CI [{primary[1]:+.3f}, {primary[2]:+.3f}]），区间{"不" if primary[1] > 0 else ""}跨 0。**
评分者是 LLM，未经人工复核前是暂定结果。

{chr(10).join(table)}

{chr(10).join(rows)}

## 主要对比按画像看

{breakdown}

## 局限

- 画像和评分都出自 LLM（Claude），职级规则也是它写的。画像是合成的，写法比真实简历整齐。
- 评分标准本身把职级差距算进分数（`eval/rubric.md`），职级规则针对的正是这一项；
  所以对照组也加了同一条规则。
- 只 pool 了四个系统各自的 top-10（共 {len(grades)} 条评分），不报 Recall。
- 语料只有 6 家科技公司。关键词基线是 Postgres `ts_rank`，没有 IDF；没有和 BM25 比。
"""  # noqa: E501 - report prose
    path = ROOT / "eval" / "reports" / "relevance-holdout.md"
    path.write_text(document)
    print(f"wrote {path.relative_to(ROOT)}")
    print("\n".join(table))
    print("\n".join(rows))


# --- spot check ---------------------------------------------------------------------------


def spotcheck(size: int = 100) -> None:
    profiles = {p.id: p.text for p in dataset.load_profiles()}
    urls = {row["external_id"]: (row["url"], row["location"]) for row in read_snapshot()}
    rows = dataset.load_grade_rows("test")
    sample = random.Random(0).sample(rows, min(size, len(rows)))  # noqa: S311 - sampling
    path = WORK / "spotcheck.csv"
    if path.exists():
        raise SystemExit(f"{path.relative_to(ROOT)} already exists; move it before redoing")
    with path.open("w", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(
            [
                "your_grade",
                "profile_id",
                "external_id",
                "title",
                "company",
                "location",
                "url",
                "profile",
            ]
        )
        for row in sample:
            url, location = urls[row.external_id]
            writer.writerow(
                [
                    "",
                    row.profile_id,
                    row.external_id,
                    row.title,
                    row.company,
                    location,
                    url,
                    profiles[row.profile_id],
                ]
            )
    print(f"{len(sample)} pairs -> {path.relative_to(ROOT)} (grades 0-3, see eval/rubric.md)")


def agreement() -> None:
    with (WORK / "spotcheck.csv").open(newline="") as handle:
        filled = [r for r in csv.DictReader(handle) if r["your_grade"].strip()]
    if not filled:
        raise SystemExit("no grades filled in yet")
    if any(r["your_grade"].strip() not in {"0", "1", "2", "3"} for r in filled):
        raise SystemExit("grades must be 0, 1, 2 or 3")
    dataset.save_spotcheck(
        [(r["profile_id"], r["external_id"], int(r["your_grade"])) for r in filled]
    )
    print(dataset.agreement_summary())


# --- CI gate ------------------------------------------------------------------------------


async def gate() -> None:
    """Freeze the graded dev jobs (vectors and skills, no text) for the CI regression test."""
    rows = dataset.load_grade_rows("dev")
    ids = sorted({row.external_id for row in rows})
    engine = eval_engine()
    async with engine.connect() as connection:
        result = await connection.execute(
            text(
                "SELECT external_id, title, company, skill_ids, embedding::text AS embedding "
                "FROM jobs WHERE external_id = ANY(CAST(:ids AS text[])) ORDER BY external_id"
            ),
            {"ids": ids},
        )
        jobs = result.all()
        weights = await load_weights(connection)
    await engine.dispose()

    vectors = np.array([json.loads(job.embedding) for job in jobs], dtype=np.float16)
    fixture = dataset.GateFixture(
        external_ids=[job.external_id for job in jobs],
        titles=[job.title for job in jobs],
        companies=[job.company for job in jobs],
        skill_ids=[tuple(job.skill_ids) for job in jobs],
        vectors=vectors,
        weights=weights,
    )
    value = dataset.gate_ndcg(fixture, OnnxEncoder(), Vocabulary.load())
    dataset.save_gate(fixture, value)
    print(f"gate fixture: {len(jobs)} jobs, baseline dev NDCG@10 {value:.4f}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("snapshot", "load", "tune", "report", "holdout", "spotcheck", "agreement", "gate"):
        commands.add_parser(name)
    for name in ("pool", "grade"):
        sub = commands.add_parser(name)
        sub.add_argument("--split", choices=("dev", "test", "holdout"), required=True)
        if name == "grade":
            sub.add_argument("--file", type=Path, required=True)
    args = parser.parse_args()

    if args.command == "grade":
        grade(args.split, args.file)
    elif args.command == "spotcheck":
        spotcheck()
    elif args.command == "agreement":
        agreement()
    elif args.command == "pool":
        asyncio.run(pool(args.split))
    else:
        asyncio.run(
            {
                "snapshot": snapshot,
                "load": load,
                "tune": tune,
                "report": report,
                "holdout": holdout,
                "gate": gate,
            }[args.command]()
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
