# Feature extractor (virality brief V1)

One function turns any video into the signal row and embeddings the scorer (V4) and ranker (V6) learn from.
The same extractor runs on brand source videos, creator submissions, posts and public examples, so features are
comparable across all of them.

```
extract.features job ─▶ store.load_subject ─▶ download from R2 ─▶ extract() ─▶ store.save
                                                                     │
         media.analysis (ingest thread): probe, audio, loudness, motion/cuts, transcript, text embeddings
         features/: keyframes, faces, OCR, brightness, loop ending, text rules, LLM labels, image/audio embeddings
```

Output:

- `video_features` row per (subject, `extractor_version`), upserted: `hook_type`, `structure`, and `signals`
  (schema in `schema.py`: hook, transcript, pacing, visual, audio, caption, posting, account, provenance).
- `embeddings` rows: `keyframe` x8 (`position` = order, timestamps in `signals.visual.keyframe_times`), `video`
  (mean of keyframes), `audio`, `transcript`, `caption`, `hook`. Re-running replaces them.

Every signal is optional. When an analyzer is missing, its fields are null and `signals.provenance.components`
says why (`"face": "unavailable: FEATURES_FACE_MODEL_PATH not set"`). Treat null as unknown, never as zero.
What ingest already stored (transcript row, `source_videos.analysis`) is reused, not recomputed.

## Analyzers

| Signal | How | Needs |
| --- | --- | --- |
| Probe, loudness, motion, cuts, transcript, text embeddings | `media.analysis` (workstream 2) | its PR; until then probe and audio fall back to ffprobe/ffmpeg |
| Keyframes, brightness, loop ending | FFmpeg + numpy | nothing extra |
| Hook type, structure, payoff | Claude Haiku 5.5 (`claude-haiku-5-5`), else Gemini 2.5 Flash-Lite, else keyword rules | `ANTHROPIC_API_KEY` or `GEMINI_API_KEY` |
| Faces, people count | MediaPipe face detector | `--extra vision` + `FEATURES_FACE_MODEL_PATH` (blaze_face_short_range.tflite) |
| On-screen text | PaddleOCR | `--extra vision` |
| Keyframe embeddings | SigLIP (`google/siglip-base-patch16-224`) | `--extra vision` |
| Audio embedding, tempo | CLAP (`laion/clap-htsat-unfused`), librosa | `--extra audio` |
| Trending-sound match | not built: needs the trending-sound index from V2 | |

The LLM call sends only text (first line, on-screen text, transcript up to 2,000 characters, caption). A failed
or refused call falls back to the rules, so one bad response never fails the job.

## Acceptance check

The brief's bar: 100 test videos at under $0.005 each, hook-type labels agree with the hand-labelled gold set
at least 80% of the time.

```bash
cd services/media
uv sync --extra vision --extra audio
uv run media-features run ~/gold-videos/*.mp4 --out features.jsonl --gold gold.csv   # gold.csv: file,hook_type
uv run media-features eval features.jsonl --gold gold.csv                            # re-score without re-running
```

It prints mean, p95 and max cost per video, agreement, and the most common confusions, and exits 1 if a target is
missed. Cost = LLM tokens at list price (`labels.PRICES_PER_MTOK`) + CPU seconds (including FFmpeg) at
`FEATURES_USD_PER_CPU_SECOND` (default $0.10 per core-hour; set it to the media host's real rate).
