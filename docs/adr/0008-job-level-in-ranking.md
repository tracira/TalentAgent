# ADR 0008: Job level in the ranking

- Status: accepted
- Date: 2026-12-25

## Context

Similarity says what a job is about and little about its level, so a student could be offered Staff
roles. G1 (semantic matching beats keyword search, ADR 0003) was not met on the first test set:
NDCG@10 0.556 against 0.473, with the 95% interval of the difference including zero.

## Decisions

**1. Take 0.04 off the score for each step between the candidate's level and the job's.**
`score = alpha * similarity + (1 - alpha) * overlap - beta * gap`. Levels run from intern and new
graduate to director. The candidate's is read from the profile text (years, or being a student), the
job's from its title (`app/matching/seniority.py`). It happens at query time on the recalled 100: no
migration, nothing re-embedded. `beta` was chosen on the dev profiles (0.671 to 0.721).

**2. Say nothing where the text says nothing.** A profile with no years and no sign of study moves no
job; a title with no level costs an experienced candidate nothing and a student two steps.

**3. The cache key carries `beta` and a version of the rules**, so a change to either serves no old
answers.

**4. G1 was tested again on 60 new profiles, by a protocol written first** (`eval/holdout.md`):

| NDCG@10 | |
|---|---|
| keyword search | 0.521 |
| keyword search with the same level rule | 0.572 |
| semantic, without the rule | 0.654 |
| semantic with the rule | 0.699 |

Semantic with the rule is 0.128 above keyword search with the rule (95% CI +0.063 to +0.194), and the
rule adds 0.046 to the semantic ranking (+0.014 to +0.080). **G1 is met**, provisionally: the grades
are an LLM's. Report: `eval/reports/relevance-holdout.md`.

## Not taken

Measured on dev only:

- Removing company boilerplate before embedding: about 0.02 more. It needs every job embedded again
  and makes a job's vector depend on the other postings of its company. The next thing to try.
- Recognising more section headers when building the job text: about 0.01, interval includes zero.
- Fusing full-text results into the ranking: no gain, and a full-text query on every cache miss.

A larger embedding model or a cross-encoder was not tried: each is a new download and more latency.

## Consequences

- The rules are rules of thumb for English text. A title that hides its level is treated as open.
- `score` in the API includes the penalty; it orders one answer and is not comparable across people.
- The rubric itself marks level mismatches down, which is what the rule targets. That is why the
  keyword baseline got the same rule, and why the smaller claim (the rule adds 0.046) is the one
  most exposed to the grader and the rule's author being the same model.
- Without the rule the semantic ranking also led keyword search on the new profiles (+0.132), so part
  of the first miss was a sample of 30.
