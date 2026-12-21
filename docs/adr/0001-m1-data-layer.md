# ADR 0001: M1 data layer

- Status: accepted
- Date: 2026-12-21

## Context

M1 puts 20,000 job postings into Postgres with embeddings and extracted skills, and has to be safe to
re-run. Several choices were open at the start, and a few changed on the way.

## Decisions

**1. Run the embedding model with `onnxruntime` and `tokenizers` directly.**
Not `fastembed` or `sentence-transformers`: fewer dependencies, no download at run time, and we
control truncation (512 tokens), pooling (CLS) and normalisation ourselves. The model is pinned by
Hugging Face revision and by sha256 of both files (`app/embeddings/spec.py`); `make model` refuses
anything that does not match. `tokenizers` is 1.x, whose API differs from 0.x: compile once, pass
truncation and padding per call.

**2. A rewritten row is detected by four things together.**
`content_hash`, `model_version`, `skills_version` and `external_id`. Any change in the text, the
model revision, the embedding template, or the skill vocabulary re-embeds that row; nothing else
does. Closed jobs stay closed on re-import.

**3. A curated skill vocabulary instead of ESCO or O\*NET.**
`app/matching/skills.tsv` has about 310 skills across tech, business, healthcare, trades and retail,
with permanent ids. The raw ESCO and O\*NET lists are large, noisy ("... software") and carry their
own licence terms. Ambiguous words ("Go", "R", "Excel", "Spring") match only in list-like context
(`app/matching/skills.py`, with tests for both directions). Revisit if M2 shows skill overlap
helps and coverage is the limit.

**4. The HNSW index is created by the migration, not after the bulk load.**
Loading first and indexing afterwards was considered. At 20K rows incremental maintenance is cheap enough
(see Measurements) and one path is simpler than two. Revisit above roughly 200K rows.

**5. Batch upserts, not `COPY` into a staging table.**
Embedding dominates the run time, and one transaction per batch makes an interrupted import resume
from where it stopped.

**6. The event tables (outbox, ledger, analytics, notifications) are created now.**
They are used from M4, but the whole schema is reviewed and migrated together.

**7. Turn onnxruntime telemetry off.**
`ort.disable_telemetry_events()` is called before the first session. The library prints a
`telemetry_1ds` warning on import in Linux containers, so this is a precaution; it has not been
verified with a network capture.

**8. Deferred.** Synthetic candidates (M2, where they are first queried), the Dockerfile copying the
model into the image (M2, when the API first needs it).

## Measurements

Taken on an arm64 Mac (CPU only, 12 cores) with a 24,000-row stand-in CSV in Kaggle's column layout
(generated text, so the numbers below describe the pipeline, not the real data):

| Check | Result |
|-------|--------|
| First import, 20,000 jobs | 843 s (about 24 jobs/s), exit 0 |
| Second import, same file and seed | 0 inserted, 0 updated, 20,000 unchanged, 0 embedded, 0.9 s |
| Rejected rows | 1,656 of 24,000 (short, not English, duplicate, missing field), matching the injected counts |
| Embeddings | 384 dimensions, unit norm, none null; one model and skills version |
| HNSW (m=16, ef_construction=64, `ef_search=100`) | recall@10 = 0.99 against an exact scan over 100 queries; 2.5 ms per query |
| Full-text search (GIN) | 2.7 ms |
| Size | jobs 28 MB, HNSW index 39 MB, GIN index 9.7 MB |
| Migrations | `downgrade base` then `upgrade head` works |
| Image | 129 MB, non-root, new dependencies import and extract skills |

Not measured: the real Kaggle file, queries under concurrent load, and a full re-embed after a
vocabulary change (expected to take about as long as the first import).

## Alternatives

- Download model at start-up: simpler, but the first request pays for it and CI depends on a third party at run time.
- `pip install sentence-transformers`: pulls PyTorch, which is far larger than the model it would load.

## Consequences

- The vocabulary covers Kaggle's non-tech postings only thinly. A job with no extracted skill is
  ranked on similarity alone, so this degrades relevance gracefully.
- Changing `skills.tsv`, `MATCHER_VERSION`, `TEMPLATE_VERSION` or the model revision causes a full
  re-embed on the next `make ingest`. That is intended and takes about 14 minutes for 20,000 jobs
  on a laptop.
