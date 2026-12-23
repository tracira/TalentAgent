"""Local latency, ANN and cache benchmarks. Not the load tests of G2 and G3, which are M6.

uv run python -I scripts/bench.py setup          build database talent_bench (~20K jobs)
uv run python -I scripts/bench.py ann            Recall@100 and HNSW vs exact under concurrency
uv run python -I scripts/bench.py load           needs the API running on talent_bench, see below
uv run python -I scripts/bench.py report         results -> loadtest/reports/m2-local.md
uv run python -I scripts/bench.py cache          hit against miss -> loadtest/reports/m3-cache.md
uv run python -I scripts/bench.py drop           delete talent_bench

For `load`, start the API in another shell with the same secret:

    export TA_JWT_SECRET=$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')
    TA_DATABASE_URL=postgresql+asyncpg://talent:talent@localhost:5432/talent_bench \
        uv run uvicorn app.main:create_app --factory --port 8077 --no-access-log --log-level warning

`cache` needs two such servers: one as above, and a second on port 8078 with
TA_CACHE_ENABLED=false as well.

`setup` needs talent_eval (`evaluate.py load`).
"""

import argparse
import asyncio
import json
import os
import platform
import random
import re
import subprocess
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Any
from uuid import UUID, uuid5

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import asyncpg  # noqa: E402
import httpx  # noqa: E402
from sqlalchemy import text  # noqa: E402
from sqlalchemy.engine import make_url  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncEngine  # noqa: E402

from app.core.config import Settings  # noqa: E402
from app.core.security import create_token  # noqa: E402
from app.db.session import create_engine  # noqa: E402
from app.embeddings.encoder import OnnxEncoder  # noqa: E402
from app.embeddings.text import build_profile_text  # noqa: E402
from app.evaluation import dataset  # noqa: E402
from app.matching.retrieval import recall  # noqa: E402
from app.matching.skills import Vocabulary  # noqa: E402

BENCH_DB = "talent_bench"
EVAL_DB = "talent_eval"
COPIES = 7  # 2,837 real jobs x 7 is the 20K scale of the latency goal
NOISE = 0.25  # length of the random vector added to each copy, relative to the original
RESULTS = ROOT / "loadtest" / "reports" / "m2-local.json"
CACHE_RESULTS = ROOT / "loadtest" / "reports" / "m3-cache.json"
CANDIDATE_NAMESPACE = UUID("6f0e3c1a-9b1d-4c55-8a53-2f0f0d9b7a10")
SUBJECT = "bench"


def url_for(database: str, *, driver: str = "postgresql+asyncpg") -> str:
    url = make_url(Settings().database_url).set(database=database, drivername=driver)
    return url.render_as_string(hide_password=False)


def save(section: str, value: Any) -> None:
    results = json.loads(RESULTS.read_text()) if RESULTS.is_file() else {}
    results[section] = value
    RESULTS.parent.mkdir(parents=True, exist_ok=True)
    RESULTS.write_text(json.dumps(results, indent=2) + "\n")


def percentiles(seconds: list[float]) -> dict[str, float]:
    p50, p95, p99 = np.percentile(np.array(seconds) * 1000, [50, 95, 99])
    return {
        "p50_ms": round(float(p50), 2),
        "p95_ms": round(float(p95), 2),
        "p99_ms": round(float(p99), 2),
    }


# --- corpus ----------------------------------------------------------------------------------


async def setup() -> None:
    admin = await asyncpg.connect(url_for("postgres", driver="postgresql"))
    await admin.execute(f"DROP DATABASE IF EXISTS {BENCH_DB} WITH (FORCE)")
    await admin.execute(f"CREATE DATABASE {BENCH_DB}")
    await admin.close()
    subprocess.run(  # noqa: ASYNC221, S603 - one-off setup, fixed argv, no shell
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=ROOT,
        env={**os.environ, "TA_DATABASE_URL": url_for(BENCH_DB)},
        check=True,
        capture_output=True,
    )

    source = await asyncpg.connect(url_for(EVAL_DB, driver="postgresql"))
    target = await asyncpg.connect(url_for(BENCH_DB, driver="postgresql"))
    skills = await source.fetch("SELECT id, name, category, aliases FROM skills")
    await target.executemany(
        "INSERT INTO skills VALUES ($1, $2, $3, $4)", [tuple(row) for row in skills]
    )
    jobs = await source.fetch(
        "SELECT external_id, title, company, location, remote, description, skill_ids, "
        "embedding::text AS embedding, model_version, skills_version, content_hash, source, url "
        "FROM jobs WHERE status = 'open' ORDER BY id"
    )
    generator = np.random.default_rng(0)
    originals = np.array([json.loads(job["embedding"]) for job in jobs], dtype=np.float32)
    started = time.monotonic()
    for copy in range(COPIES):
        vectors = originals.copy()
        if copy:
            noise = generator.standard_normal(vectors.shape).astype(np.float32)
            vectors += NOISE * noise / np.linalg.norm(noise, axis=1, keepdims=True)
            vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
        suffix = f" #{copy}" if copy else ""
        rows = [
            (
                f"{job['external_id']}{suffix}", job["title"], f"{job['company']}{suffix}",
                job["location"], job["remote"], job["description"], job["skill_ids"],
                json.dumps(vector.tolist()), job["model_version"], job["skills_version"],
                job["content_hash"], job["source"], job["url"],
            )
            for job, vector in zip(jobs, vectors, strict=True)
        ]  # fmt: skip
        await target.executemany(
            "INSERT INTO jobs (external_id, title, company, location, remote, description, "
            "skill_ids, embedding, model_version, skills_version, content_hash, source, url) "
            "VALUES ($1, $2, $3, $4, $5, $6, $7, $8::text::vector, $9, $10, $11, $12, $13)",
            rows,
        )
    await target.execute("VACUUM ANALYZE")
    total = await target.fetchval("SELECT count(*) FROM jobs")
    await source.close()
    await target.close()
    print(f"{BENCH_DB}: {total} jobs in {time.monotonic() - started:.0f}s")


async def drop() -> None:
    admin = await asyncpg.connect(url_for("postgres", driver="postgresql"))
    await admin.execute(f"DROP DATABASE IF EXISTS {BENCH_DB} WITH (FORCE)")
    await admin.close()
    print(f"dropped {BENCH_DB}")


# --- ANN quality and HNSW vs exact -----------------------------------------------------------


def query_vectors() -> list[Any]:
    """The 60 evaluation profiles, embedded the way the API embeds a profile."""
    encoder, vocab = OnnxEncoder(), Vocabulary.load()
    texts = [
        build_profile_text(p.text, vocab.names(vocab.extract(p.text)))
        for p in dataset.load_profiles()
    ]
    return list(encoder.encode(texts))


async def search(
    engine: AsyncEngine, vector: Any, model_version: str, *, ef_search: int | None
) -> tuple[list[int], float]:
    """Top 100 ids and the time taken; ef_search None means an exact scan."""
    started = time.perf_counter()
    async with engine.connect() as connection, connection.begin():
        if ef_search is None:
            await connection.execute(text("SET LOCAL enable_indexscan = off"))
        found = await recall(
            connection, vector, model_version, limit=100, ef_search=ef_search or 100
        )
    return [job.job_id for job in found], time.perf_counter() - started


async def plan_of(engine: AsyncEngine, vector: Any) -> str:
    query = (
        "EXPLAIN SELECT id FROM jobs WHERE status = 'open' "
        "ORDER BY embedding <=> CAST(CAST(:v AS text) AS vector) LIMIT 100"
    )
    async with engine.connect() as connection:
        lines = await connection.execute(text(query), {"v": json.dumps(vector.tolist())})
        plan = "\n".join(row[0] for row in lines)
    return "HNSW index scan" if "jobs_embedding_hnsw" in plan else "sequential scan"


async def concurrency_run(
    engine: AsyncEngine, vectors: list[Any], model_version: str, *,
    ef_search: int | None, workers: int, seconds: float,
) -> dict[str, float]:  # fmt: skip
    times: list[float] = []
    deadline = time.perf_counter() + seconds

    async def worker(seed: int) -> None:
        choose = random.Random(seed)  # noqa: S311 - load pattern
        while time.perf_counter() < deadline:
            _, took = await search(
                engine, choose.choice(vectors), model_version, ef_search=ef_search
            )
            times.append(took)

    started = time.perf_counter()
    await asyncio.gather(*(worker(i) for i in range(workers)))
    return {"qps": round(len(times) / (time.perf_counter() - started)), **percentiles(times)}


async def ann(seconds: float) -> None:
    vectors = query_vectors()
    output: dict[str, Any] = {}
    for database in (EVAL_DB, BENCH_DB):
        engine = create_engine(
            Settings(database_url=url_for(database), db_pool_size=32, db_pool_timeout_s=30),
            statement_timeout_ms=30_000,
        )
        async with engine.connect() as connection:
            jobs = await connection.scalar(text("SELECT count(*) FROM jobs WHERE status='open'"))
            model_version = await connection.scalar(text("SELECT model_version FROM jobs LIMIT 1"))
        entry: dict[str, Any] = {"jobs": jobs, "plan": await plan_of(engine, vectors[0])}

        exact = [await search(engine, v, model_version, ef_search=None) for v in vectors]
        rows = []
        for ef_search in (40, 100, 200):
            for vector in vectors:  # warm the cache before timing
                await search(engine, vector, model_version, ef_search=ef_search)
            recalls, times = [], []
            for vector, (truth, _) in zip(vectors, exact, strict=True):
                for _ in range(3):
                    found, took = await search(engine, vector, model_version, ef_search=ef_search)
                    times.append(took)
                recalls.append(len(set(found) & set(truth)) / len(truth))
            rows.append(
                {"ef_search": ef_search, "recall_mean": round(float(np.mean(recalls)), 4),
                 "recall_min": round(min(recalls), 2), **percentiles(times)}
            )  # fmt: skip
        entry["recall"] = rows

        served = Settings().hnsw_ef_search
        entry["concurrency"] = [
            {
                "workers": workers,
                "search": "exact" if ef_search is None else f"hnsw ef={ef_search}",
                **await concurrency_run(
                    engine, vectors, model_version,
                    ef_search=ef_search, workers=workers, seconds=seconds,
                ),
            }
            for workers in (1, 8, 32)
            for ef_search in (served, None)
        ]  # fmt: skip
        output[database] = entry
        await engine.dispose()
        print(database, json.dumps(entry))
    save("ann", output)


# --- the API under load ----------------------------------------------------------------------


def profiles(count: int) -> list[str]:
    """Synthetic profiles stitched from sentences of the evaluation profiles."""
    sentences = [re.split(r"(?<=\.)\s+", p.text) for p in dataset.load_profiles()]
    choose = random.Random(0)  # noqa: S311 - synthetic data
    out = []
    for i in range(count):
        first, second = choose.sample(sentences, 2)
        out.append(" ".join([*choose.sample(first, min(2, len(first))), choose.choice(second),
                             f"Profile {i}."]))  # fmt: skip
    return out


async def create_candidates(
    client: httpx.AsyncClient, count: int
) -> tuple[list[str], dict[str, float]]:
    ids = [str(uuid5(CANDIDATE_NAMESPACE, str(i))) for i in range(count)]
    slots = asyncio.Semaphore(4)
    times: list[float] = []

    async def put(candidate: str, profile: str) -> None:
        async with slots:
            started = time.perf_counter()
            response = await client.put(
                f"/v1/candidates/{candidate}/profile", json={"profile_text": profile}
            )
            response.raise_for_status()
            if response.json()["changed"]:
                times.append(time.perf_counter() - started)

    await asyncio.gather(*map(put, ids, profiles(count)))
    return ids, {"written": len(times), "concurrency": 4, **(percentiles(times) if times else {})}


_SAMPLE = re.compile(r"^(\w+)_bucket\{(.*)\} ([0-9.e+]+)$")


async def histograms(client: httpx.AsyncClient) -> dict[tuple[str, str], dict[float, float]]:
    """(metric, stage or route) -> {bucket edge: cumulative count}."""
    out: dict[tuple[str, str], dict[float, float]] = defaultdict(dict)
    for line in (await client.get("/metrics")).text.splitlines():
        if not (match := _SAMPLE.match(line)):
            continue
        name, raw, value = match.groups()
        labels = dict(re.findall(r'(\w+)="([^"]*)"', raw))
        key = labels.get("stage") or labels.get("route", "")
        edge = float(labels["le"].replace("+Inf", "inf"))
        series = out[name, key]
        series[edge] = series.get(edge, 0.0) + float(value)
    return out


def quantile(buckets: dict[float, float], q: float) -> float | None:
    """As Prometheus histogram_quantile: linear inside the bucket that holds the quantile."""
    edges = sorted(buckets)
    total = buckets[edges[-1]]
    if not total:
        return None
    lower, below = 0.0, 0.0
    for edge in edges:
        if buckets[edge] >= q * total:
            if edge == float("inf"):
                return lower
            return lower + (edge - lower) * (q * total - below) / (buckets[edge] - below)
        lower, below = edge, buckets[edge]
    return lower


async def open_loop(
    client: httpx.AsyncClient, ids: list[str], rate: float, seconds: float, seed: int
) -> dict[str, Any]:
    """Requests leave on a fixed schedule whether or not earlier ones have finished.

    Latency counts from the scheduled time, so a stalled server cannot hide its queue
    (coordinated omission).
    """
    choose = random.Random(seed)  # noqa: S311 - load pattern
    latencies: list[float] = []
    lags: list[float] = []
    failures: dict[str, int] = defaultdict(int)

    async def one(candidate: str, due: float) -> None:
        lags.append(time.perf_counter() - due)
        try:
            response = await client.get(f"/v1/candidates/{candidate}/matches")
            if response.status_code != 200:
                failures[str(response.status_code)] += 1
        except httpx.HTTPError as error:
            failures[type(error).__name__] += 1
        latencies.append(time.perf_counter() - due)

    tasks = []
    start = time.perf_counter()
    for i in range(int(rate * seconds)):
        due = start + i / rate
        if (wait := due - time.perf_counter()) > 0:
            await asyncio.sleep(wait)
        tasks.append(asyncio.create_task(one(choose.choice(ids), due)))
    await asyncio.gather(*tasks)
    elapsed = time.perf_counter() - start
    return {
        "target_rps": rate,
        "achieved_rps": round(len(latencies) / elapsed, 1),
        "requests": len(latencies),
        "errors": dict(failures),
        "generator_lag_p99_ms": round(float(np.percentile(lags, 99)) * 1000, 2),
        **percentiles(latencies),
    }


async def load(base_url: str, rates: list[float], seconds: float, label: str) -> None:
    settings = Settings()  # TA_JWT_SECRET from the environment, the same one the server has
    headers = {"Authorization": f"Bearer {create_token(settings, SUBJECT, ttl_s=7200)}"}
    limits = httpx.Limits(max_connections=400, max_keepalive_connections=400)
    async with httpx.AsyncClient(
        base_url=base_url, headers=headers, timeout=10, limits=limits
    ) as client:
        ids, writes = await create_candidates(client, 1000)
        print("profile writes", writes)
        runs = []
        for rate in rates:
            await open_loop(client, ids, rate, 10, seed=1)  # warm-up, discarded
            before = await histograms(client)
            run = await open_loop(client, ids, rate, seconds, seed=2)
            after = await histograms(client)
            stages = {}
            for key, series in after.items():
                delta = {e: c - before.get(key, {}).get(e, 0.0) for e, c in series.items()}
                name = key[1]
                if key[0] == "http_request_duration_seconds" and "matches" in name:
                    name = "server total"
                elif key[0] != "match_stage_duration_seconds":
                    continue
                if (value := quantile(delta, 0.95)) is not None:
                    stages[name] = round(value * 1000, 2)
            run["server_p95_ms"] = stages
            runs.append(run)
            print(json.dumps(run))
    previous = json.loads(RESULTS.read_text()) if RESULTS.is_file() else {}
    all_loads = previous.get("load", {})
    all_loads[label] = {"seconds": seconds, "writes": writes, "runs": runs}
    save("load", all_loads)


# --- report ----------------------------------------------------------------------------------


def machine() -> str:
    cpu = platform.processor() or platform.machine()
    if sys.platform == "darwin":
        cpu = subprocess.run(  # noqa: S603 - fixed argv
            ["/usr/sbin/sysctl", "-n", "machdep.cpu.brand_string"], capture_output=True, text=True
        ).stdout.strip()
    return f"{cpu}, {os.cpu_count()} cores, {platform.system()} {platform.machine()}"


def table(header: list[str], rows: list[list[Any]]) -> str:
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    lines += ["| " + " | ".join(str(cell) for cell in row) + " |" for row in rows]
    return "\n".join(lines)


def report(notes: Path | None) -> None:
    results = json.loads(RESULTS.read_text())
    hand_written = RESULTS.with_name("m2-local-notes.md")
    if notes is None and hand_written.is_file():
        notes = hand_written
    stages = ["server total", "auth", "load_candidate", "recall", "rerank", "serialize"]
    parts = [
        "# M2 本地基准",
        "",
        "由 `scripts/bench.py report` 从 `m2-local.json` 生成。机器："
        f"{machine()}。Postgres、API 和发压脚本在同一台机器上，"
        "数字只说明本机情况，不是 G2（那个在 M6 用独立压测机测）。",
    ]
    if notes is not None:
        parts += ["", notes.read_text().strip()]
    for label, run_set in results.get("load", {}).items():
        rows = [
            [r["target_rps"], r["achieved_rps"], sum(r["errors"].values()), r["p50_ms"],
             r["p95_ms"], r["p99_ms"], r["generator_lag_p99_ms"]]
            for r in run_set["runs"]
        ]  # fmt: skip
        parts += [
            "",
            f"## 匹配接口，{label}（每档 {run_set['seconds']:.0f} 秒，另有 10 秒预热）",
            "",
            table(["目标 RPS", "实际 RPS", "错误", "p50 ms", "p95 ms", "p99 ms",
                   "发压端滞后 p99 ms"], rows),
            "",
            "服务端各阶段 p95（ms，由 Prometheus 直方图插值，精度受桶宽限制）：",
            "",
            table(["目标 RPS", *stages], [
                [r["target_rps"], *(r["server_p95_ms"].get(s, "-") for s in stages)]
                for r in run_set["runs"]
            ]),
        ]  # fmt: skip
        writes = run_set["writes"]
        if writes.get("written"):
            parts += [
                "",
                f"写画像（PUT，含算向量，并发 {writes['concurrency']}，{writes['written']} 次）："
                f"p50 {writes['p50_ms']} ms，p95 {writes['p95_ms']} ms。",
            ]
    for database, entry in results.get("ann", {}).items():
        parts += [
            "",
            f"## ANN：{entry['jobs']} 个职位（{database}，不加提示时规划器选 {entry['plan']}）",
            "",
            table(["ef_search", "Recall@100 均值", "最低", "p50 ms", "p95 ms"], [
                [r["ef_search"], r["recall_mean"], r["recall_min"], r["p50_ms"], r["p95_ms"]]
                for r in entry["recall"]
            ]),
            "",
            table(["并发", "查询方式", "QPS", "p50 ms", "p95 ms", "p99 ms"], [
                [r["workers"], r["search"], r["qps"], r["p50_ms"], r["p95_ms"], r["p99_ms"]]
                for r in entry["concurrency"]
            ]),
        ]  # fmt: skip
    path = RESULTS.with_suffix(".md")
    path.write_text("\n".join(parts) + "\n")
    print(f"wrote {path.relative_to(ROOT)}")


# --- the cache -------------------------------------------------------------------------------


async def hit_and_miss(base_url: str, token: str, count: int) -> tuple[dict[str, Any], str]:
    """One request at a time: each candidate is read cold, then again. Returns one URL too."""
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(base_url=base_url, headers=headers, timeout=10) as client:
        ids, _ = await create_candidates(client, count + 50)  # a PUT leaves the cache cold

        async def read(candidate: str) -> tuple[float, str]:
            started = time.perf_counter()
            response = await client.get(f"/v1/candidates/{candidate}/matches")
            response.raise_for_status()
            return time.perf_counter() - started, response.headers["x-cache"]

        for candidate in ids[count:]:
            await read(candidate)  # warm-up, discarded
        times: dict[str, list[float]] = {"miss": [], "hit": []}
        for candidate in ids[:count]:
            for expected in times:
                seconds, status = await read(candidate)
                if status != expected:
                    raise SystemExit(f"expected a cache {expected}, got {status}")
                times[expected].append(seconds)
    results = {
        status: {"mean_ms": round(float(np.mean(values)) * 1000, 2), **percentiles(values)}
        for status, values in times.items()
    }
    return results, f"{base_url}/v1/candidates/{ids[0]}/matches"


def apache_bench(url: str, token: str, requests: int, concurrency: int) -> dict[str, float]:
    """As many requests as one server takes, from a load generator that is not the limit."""
    command = ["/usr/sbin/ab", "-q", "-k", "-n", str(requests), "-c", str(concurrency)]
    command += ["-H", f"Authorization: Bearer {token}", url]
    out = subprocess.run(command, capture_output=True, text=True, check=True).stdout  # noqa: S603

    def number(pattern: str) -> float:
        match = re.search(pattern, out)
        return float(match.group(1)) if match else 0.0

    return {
        "rps": number(r"Requests per second:\s+([\d.]+)"),
        "p50_ms": number(r"\n\s+50%\s+(\d+)"),
        "p95_ms": number(r"\n\s+95%\s+(\d+)"),
        "failed": number(r"Failed requests:\s+(\d+)") + number(r"Non-2xx responses:\s+(\d+)"),
    }


async def count_jobs() -> int:
    connection = await asyncpg.connect(url_for(BENCH_DB, driver="postgresql"))
    try:
        return int(await connection.fetchval("SELECT count(*) FROM jobs WHERE status = 'open'"))
    finally:
        await connection.close()


def cache(url: str, uncached_url: str, count: int, requests: int) -> None:
    token = create_token(Settings(), SUBJECT, ttl_s=7200)
    latency, cached_one = asyncio.run(hit_and_miss(url, token, count))
    uncached_one = cached_one.replace(url, uncached_url)
    throughput = {
        "off": apache_bench(uncached_one, token, requests, 32),
        "all hits": apache_bench(cached_one, token, requests, 32),
    }
    jobs = asyncio.run(count_jobs())
    results = {"jobs": jobs, "candidates": count, "latency": latency, "throughput": throughput}
    CACHE_RESULTS.write_text(json.dumps(results, indent=2) + "\n")
    cache_report(results)


def cache_report(results: dict[str, Any]) -> None:
    miss, hit = results["latency"]["miss"], results["latency"]["hit"]
    off, on = results["throughput"]["off"], results["throughput"]["all hits"]
    ratio = off["rps"] / on["rps"]  # the cost of a hit, in misses
    rates = [0.5, 0.8, 0.9, 0.95]
    needed = 0.75 / (1 - ratio) if ratio < 0.25 else None
    parts = [
        "# M3 本地基准：匹配缓存",
        "",
        f"由 `scripts/bench.py cache` 生成。机器：{machine()}。{results['jobs']} 个职位，"
        "每个服务 1 个 Uvicorn worker；Postgres、Redis、API 和发压工具在同一台机器上。"
        "**这不是 G3**：那要用独立压测机、真实的访问分布和 k6（M6）。",
        "",
        f"## 单个请求（一次一个，{results['candidates']} 个候选人各读两次）",
        "",
        table(["缓存", "平均 ms", "p50 ms", "p95 ms"], [
            [name, r["mean_ms"], r["p50_ms"], r["p95_ms"]]
            for name, r in (("未命中", miss), ("命中", hit))
        ]),
        "",
        "## 单 worker 能扛多少（`ab`，并发 32，反复读同一个候选人）",
        "",
        table(["缓存", "RPS", "p50 ms", "p95 ms", "失败"], [
            [name, round(r["rps"]), int(r["p50_ms"]), int(r["p95_ms"]), int(r["failed"])]
            for name, r in (("关闭", off), ("开启，全部命中", on))
        ]),
        "",
        "## 按命中率推算吞吐倍数",
        "",
        f"命中一次的开销是未命中的 {ratio:.2f} 倍，记为 r。命中率为 h 时，"
        "吞吐约为不用缓存时的 1 / ((1 − h) + h·r) 倍（推算，没有实测混合流量）：",
        "",
        table(["命中率", *(f"{h:.0%}" for h in rates)], [
            ["吞吐倍数", *(f"{1 / ((1 - h) + h * ratio):.1f}×" for h in rates)]
        ]),
        "",
        f"要达到 G3 的 4 倍，命中率需要 ≥ {needed:.0%}。" if needed is not None
        else "按这个 r，命中率到 100% 也达不到 G3 的 4 倍。",
    ]  # fmt: skip
    path = CACHE_RESULTS.with_suffix(".md")
    path.write_text("\n".join(parts) + "\n")
    print(f"wrote {path.relative_to(ROOT)}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("setup")
    commands.add_parser("drop")
    commands.add_parser("ann").add_argument("--seconds", type=float, default=10)
    run = commands.add_parser("load")
    run.add_argument("--url", default="http://127.0.0.1:8077")
    run.add_argument("--rates", type=float, nargs="+", default=[50, 100, 200])
    run.add_argument("--seconds", type=float, default=60)
    run.add_argument("--label", required=True, help="how the server was started, for the report")
    commands.add_parser("report").add_argument("--notes", type=Path)
    run = commands.add_parser("cache")
    run.add_argument("--url", default="http://127.0.0.1:8077")
    run.add_argument("--uncached-url", default="http://127.0.0.1:8078")
    run.add_argument("--candidates", type=int, default=500)
    run.add_argument("--requests", type=int, default=20_000)
    args = parser.parse_args()

    if args.command == "cache":
        cache(args.url, args.uncached_url, args.candidates, args.requests)
    elif args.command == "report":
        report(args.notes)
    elif args.command == "load":
        asyncio.run(load(args.url, args.rates, args.seconds, args.label))
    elif args.command == "ann":
        asyncio.run(ann(args.seconds))
    else:
        asyncio.run(setup() if args.command == "setup" else drop())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
