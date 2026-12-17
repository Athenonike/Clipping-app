# services/media

Python 3.12 service for video and ML work. Two entry points share one codebase:

- `media-api` — FastAPI (`/health`, `/ready`). Add synchronous endpoints here only if the web app needs an answer in-request.
- `media-worker` — claims jobs from the Postgres queue and runs handlers. Everything slow (FFmpeg, transcription,
  embeddings, LLM calls, metric pulls) is a job.

## Adding a job handler

1. Add the payload (and optional result) schema to `packages/contracts/schemas/contracts.schema.json` and the type to
   `jobs.registry.json`, then `pnpm contracts:gen`. (Most workstream job types are already registered.)
2. Create `src/media/handlers/<area>.py`:

   ```python
   from clipping_contracts.models import IngestVideoPayload
   from . import JobContext, PermanentError, handler


   @handler("ingest.video")
   def ingest(
       payload: IngestVideoPayload, ctx: JobContext
   ) -> None: ...  # use ctx.conn for SQL (committed on success, rolled back on error)
   ```
3. Import the module at the bottom of `src/media/handlers/__init__.py`.

Raise `PermanentError` for bad input (no retry). Any other exception is retried with backoff. A background heartbeat
keeps the lease alive for long jobs. The worker only claims types that have a handler.

## Ingest and moments (workstream 2)

```
brand upload ─▶ ingest.video ─────────────────────────────▶ find.moments ─────────────▶ status ready
               probe, then in parallel:                     Claude picks 5–10 sentence    NOTIFY moments_ready
                 normalize → 1080x1920 H.264 (+3 thumbs)    ranges (rules picker if no    {source_video_id, org_id,
                 audio → loudness/s → Whisper words         key, on error, or no speech)  campaign_id, count}
                 low-res frames → motion/s + shot cuts      energy score + embedding
```

| Writes | What |
| --- | --- |
| `source_videos` | `status` (processing → ready / failed), `duration_s`, `width`, `height`, `fps`, `normalized_r2_key`, `thumbnail_r2_key`, `error`, and `analysis` (below) |
| `source_videos.analysis` | `version`, `probe`, `shots` `[[s,e]…]`, `cuts`, `loudness_db` and `motion` (one value per second), `thumbnails` (R2 keys), `has_speech`, `timings`, `moments` `{count, picked_by}` |
| `transcripts` | one row per video: `text`, `words` `[{w,s,e,p}]`, `language`, `model` |
| `moments` | `start_s`, `end_s` (3–20 s, never mid-word, snapped to a shot cut within 0.5 s), `topic`, `reason`, `kind`, `energy_score` 0–1, `rank`, `picked_by` |
| `embeddings` | one `kind='moment'` row per moment (`model`, `dims` recorded; default `BAAI/bge-small-en-v1.5`, 384) |

Re-running `find.moments` replaces a video's moments, unless hooks already point at them (then it refuses).
Bad files (not a video, over `MAX_SOURCE_SECONDS`) fail permanently and set `status = 'failed'` with the reason.

Reusable building blocks live in `media.analysis` (`ffmpeg.probe`, `normalize`, `signals`, `transcribe`, `embed`)
and `media.moments` (sentence splitting, energy, candidate windows, the Claude picker). The virality feature
extractor uses them through `media/features/analysis_adapter.py`.

Speed: `scripts/bench_ingest.py` times a 10-minute 1080p video. On 4 CPU cores ingest takes about 160 s without
speech-to-text (normalizing is the long pole; transcription runs beside it). Whisper `base` is the default to keep
the whole job under 5 minutes; set `WHISPER_MODEL=small` for better transcripts on bigger machines.

Tests use three generated sample videos (`tests/fixtures/videos.py`: a landscape app demo with scripted speech,
a silent vertical screen recording, a square 60 fps podcast) with their scripted transcripts standing in for
Whisper, and the offline `hash` embedder, so CI needs no model downloads.

## Run

```bash
uv sync
uv run media-api                    # http://localhost:8000/health
uv run media-worker                 # forever; --once to drain and exit
uv run pytest                       # MEDIA_DB_TESTS=1 + DATABASE_URL for the queue tests
uv run ruff check . && uv run mypy
```

Storage helpers (`media.storage`) and token encryption (`media.crypto`) match the web app's byte for byte; tests in both
languages share the same vectors.
