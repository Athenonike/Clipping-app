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

## Pattern library (virality brief V2)

`src/media/corpus/` collects public Shorts and Reels through the YouTube Data API and the Instagram Graph API,
labels each against the same account's median, and mines weekly patterns with a held-out check. Jobs
`corpus.collect`, `corpus.refresh`, `build.patterns`; run `uv run media-corpus sweep` from cron (hourly is
plenty). Without API keys set `CORPUS_FAKE_APIS=1`. Details in `src/media/corpus/README.md`.
