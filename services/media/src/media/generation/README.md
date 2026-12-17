# Brief engine (workstream 3)

One processed source video in, 30-50 distinct, scored **draft** briefs out. Runs as the `generate.briefs` job,
which the brand dashboard enqueues once a video is `ready` (workstream 4, `requestBriefs`).

```
load_source        brand, campaign audience, top moments (<= 10) with the words spoken inside each
retrieve           V2 patterns + viral examples, V3 own hits/misses (scoring.retrieval, shared with the judge)
write (writer.py)  one Claude call per moment, in parallel: 2 hooks x 8 hook types, each with spoken line,
                   on-screen text (<= 8 words), opening and a concrete first shot; 4 captions; comment keyword
combine            hook x suitable formats (+ opening, length, caption, CTA) -> ~300 candidates
insert             generation_batches (running), hooks, variants (with opening)
score_and_select   V4: predictions, MMR/random/explore picks, distinctness, arms   (media.scoring)
write briefs       BriefContent per pick: shot list, source clip, on-screen text, caption, CTA, disclosure,
                   tracking placeholders; prediction_id, predicted_band, experiment_arm; status draft
```

Everything runs in the job's transaction: a failure writes nothing and the queue retries. A retried job that
already committed returns its batch (`params.job_id`).

## Distinctness

Platforms suppress near-duplicates, and the build plan's rule is that two briefs must differ in **source
moment, opening or edit format**, never only in hook and caption text. Each variant therefore stores its
`opening` (what the viewer sees in the first 1-2 s: `face_cam`, `result_first`, `screen_first`, `text_card`,
`reaction_cold_open`, `in_scene`, `motion_hook`), and the selector gets two hard keys per candidate: the hook
id and the structure `moment|opening|format`. No two picks share either key, on top of V4's similarity
threshold. Formats are limited to openings they can physically start with (`taxonomy.FORMAT_OPENINGS`) and
hook types are crossed with the formats that suit them (`taxonomy.HOOK_FORMATS`).

## Hook writer

`AnthropicWriter` (default model `claude-opus-5-5`, effort `medium`, structured output, server-side refusal
fallback, cached system prompt with the retrieved context). The prompt asks for concrete, creator-voiced hooks
that pay off in 3 s, are deliverable by the moment's own footage, and avoid what our past misses did; no
unverifiable claims. Output is cleaned (duplicates dropped, per-type cap, on-screen text trimmed to 8 words). A
moment whose call fails, or returns fewer than 4 hook types, falls back to `TemplateWriter` and the batch
records a note in `params.generation.notes`.

`TemplateWriter` is fill-in-the-blank and exists for tests and local dev. Its briefs must never reach a
creator; with no `ANTHROPIC_API_KEY`, `GEN_WRITER=auto` uses it, so set the key before real campaigns.

## Review

```bash
cd services/media
uv run media-briefs run <campaign_id> <source_video_id>            # generate, checklist + markdown, roll back
uv run media-briefs run <campaign_id> <source_video_id> --commit   # keep the draft briefs
uv run media-briefs run ... --writer fake                          # offline, fake Claude client
uv run media-briefs show <generation_batch_id>
```

The checklist (`checklist.py`) checks counts, distinctness, hook-type and format variety, on-screen word limit,
disclosure, CTA, shot list, clip timestamps, arm and band. It cannot tell whether a hook is good; a person
reading the markdown can, and the model-vs-random test (V5) is what proves it.

## Not done here

- Remotion starter cuts (optional in the build plan).
- The judge does not see the opening yet (the `VariantSpec` contract has no field for it).
- Measured with a real key on Dec 17, 2026 (scripted 2-minute finance-app video, 5 moments): 300 candidates,
  40 briefs, all checklist items ok, no writer fallbacks, 49 s, $0.72 for writer (Opus 5.5) and judge
  (Sonnet 5.5) together. Hook quality was only read by eye, not tested.
