# Scorer and selector (virality brief V4)

`score(variant)` predicts how a candidate brief will do relative to the posting creator's normal results, and the
selector turns ~300 scored candidates into 30-50 distinct briefs, split across the online test's arms. Every later
stage (V6 trained ranker, bandit) implements the same `Scorer` protocol, so callers never change.

```
generate.briefs (workstream 3) writes ~300 hooks + variants for a generation batch
        │
        ▼
score_and_select(conn, batch_id, target_count=40, random_share=0.5, explore_share=0.2)
  1. retrieval   patterns + viral examples (V2 tables), our own hits and misses (V3 view)
  2. score       rules + listwise Claude judge + pattern fit  ->  ScoreResult per candidate
  3. store       one predictions row per candidate (append-only)
  4. select      seeded, interleaved slots: model (MMR) / random (control) / explore (Thompson)
  5. write       variants.status, selection_arm, selection_rank; generation_batches.params.selection,
                 scorer_version; model_versions row
        │
        ▼
generator writes briefs for the selected variants (prediction_id from outcome.prediction_ids)
```

## Stage A score

| Criterion | Weight | Source |
| --- | --- | --- |
| specific | 0.20 | Claude judge |
| pain_or_result | 0.20 | Claude judge |
| fast_payoff | 0.20 | Claude judge |
| creator_fit | 0.15 | Claude judge |
| pattern_fit | 0.15 | strongest matching V2 boost pattern's viral-versus-normal ratio (CI bound nearest 1), capped low when an avoid pattern matches |
| short_text | 0.10 | rule: on-screen text in the first 3 s at most 8 words |

`overall` is the weighted mean. A candidate **passes** (eligible for any slot, random ones included) at
`overall >= 4.5` with no veto. Vetoes: empty hook, more than 14 on-screen words, or the judge flags a misleading
claim, undeliverable clickbait or a platform-rule problem.

`predicted_lift = 0.3 * (overall - 5) / 5` (log scale, so at most about +/-35% views) and `uncertainty = 0.8`,
plus 0.25 for a hook type x format we have no outcomes for. These numbers are deliberately cautious: Stage A has
no outcome data, and the design doc's evidence is that zero-shot judges are near chance at picking winners. It
filters weak candidates and enforces best practice; V6 replaces the mapping with a model trained on V3's labels.

`ScoreResult.rubric` holds every criterion plus `overall` and `pass`. `model_version` is
`scorer-A:<rubric version>+<judge>`, e.g. `scorer-A:rubric-a1+llm:claude-sonnet-5-5`. Bump `RUBRIC_VERSION`
in `rubric.py` whenever criteria, weights or thresholds change.

The judge sends candidate text only (hook, on-screen text, format, length, caption) in chunks of 25, in parallel,
with the rubric and retrieved context in a cached system prompt. Candidates are shuffled (seeded) before chunking
to spread position bias. A failed or refused chunk falls back to keyword rules for those candidates and is
recorded in `reasons` and `params.scoring.judge_failed_calls`; one bad call never fails the batch. Sonnet 5.5
calls use the API's server-side refusal fallback.

## Selection

- **Distinctness**: two picks are too similar when `0.6 * text + 0.25 * moment + 0.15 * format >= 0.75`. Text is
  the cosine of hook + on-screen text embeddings (`media.analysis.embed` when installed, else hashed n-grams);
  moment is 1 for the same clip, or the cosine of moment embeddings (`embeddings.kind = 'moment'`) when present.
  The rule applies to every arm.
- **Arms**: `random_share` of all slots are random (uniform among passing candidates), `explore_share` of the rest
  are explore, the remainder model. With the defaults, 40 slots = 20 random, 4 explore, 16 model. Arms take turns
  in a seeded, shuffled order, so neither the model nor the control gets first claim on the best candidates.
- **Model** picks maximise `0.7 * normalised lift - 0.3 * max similarity to anything already picked` (MMR).
- **Explore** picks are a Thompson draw from `N(predicted_lift, uncertainty)` with a bonus for untested arms.
- **Variety quota**: at least 4 hook types and 3 formats in a set of 30 or more (scaled down for smaller sets),
  enforced on model and explore picks, counting every pick.
- `selection_rank` is 1..n by predicted lift within the selected set. Unselected variants are `discarded` with
  `selection_arm` null. Slots that cannot be filled with distinct passing candidates stay empty and are reported
  (`params.selection.unfilled`), never padded.

`generation_batches.params.selection` = `{seed, random_share, explore_share, slots, filled, unfilled,
max_pair_similarity}`; the experiment report (V5) reads it, and the seed reproduces the exact split.

## Retrieval

Patterns are V2's facet-item conjunctions (`hook_type=pov|hook_named_pain`); candidates are described with
`media.corpus.facets` + `traits_from_text` when V2 is installed, else an identical local copy (checked to agree on
300 synthetic candidates). Structure and payoff are unknown before filming, so patterns needing them never match.

Only sources the design doc allows: V2's pattern library (official YouTube and Instagram APIs) and our own
creators' outcomes from V3. Missing tables or columns (V2/V3 not merged yet) give a thinner context plus a note
in `params.scoring.notes`, not an error. Our own hits and misses come from the same brand only
(`RETRIEVAL_OWN_SCOPE=org`); pooling across brands needs the consent terms from the design doc's legal review.

## Benchmark (acceptance check)

```bash
cd services/media
uv run media-scorer bench                       # offline rules judge
uv run media-scorer bench --judge fake --latency 4   # fake Claude: parallelism + estimated token cost
uv run media-scorer bench --judge anthropic     # real Claude (ANTHROPIC_API_KEY; costs roughly $0.20-0.50)
uv run media-scorer bench --judge anthropic --model claude-haiku-5-5
uv run media-scorer batch <generation_batch_id> # a real batch in DATABASE_URL
```

The bar: 300 candidates scored and 40 picked in under 60 s for under $0.70, no two picks at or above the
similarity threshold. It exits 1 when a target is missed. The synthetic candidates are for timing and plumbing
only; they say nothing about whether the scores are right. That is V5's online test.
