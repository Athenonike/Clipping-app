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

## Render step: finished videos (workstream 3)

`render.brief` turns one brief into a finished 1080x1920 MP4 from the source video's normalized master, stored
at `orgs/{org}/renders/{brief_id}/video.mp4` (+ `cover.jpg`) with a `renders` row (migration
`20261217080000_renders.sql`). `generate.briefs` queues one per brief (`RENDER_ON_GENERATE=1`, default).
Code: `src/media/render` (`plan.py` decides what is shown when, `ass.py` writes the text layer, `encode.py` runs
ffmpeg, `looks.py` holds the six visual looks, `job.py` is the database side).

- Burned in: hook line at the open, the brief's on-screen text as a title, captions from the word-timed
  transcript with the spoken word highlighted, the CTA when it has no per-creator placeholder.
- Openings rendered from footage: `result_first` (payoff teaser, then the clip), `text_card` (hook card over
  the dimmed opening), `motion_hook` (punch-in zoom). Other openings, and every format but `clip_edit`, need
  the creator: the render is the clip layer and `creator_todo` says what to film. `ready_to_post` is true only
  when nothing is left to film. Nothing a creator must film is faked.
- Sources that already carry burned-in captions: set `source_videos.analysis.has_burned_captions = true` (or
  `--no-captions` on the CLI) so captions are not doubled.
- Text stays inside the area Reels, TikTok and Shorts leave clear (`plan.SAFE_*`). Briefs of one batch get
  different looks by their place in the batch. Fonts come from fonts-inter, fonts-dejavu-core and
  fonts-liberation (installed in the Dockerfile).

```
uv run media-render file VIDEO briefs.json --words words.json --out out/   # local, no DB or R2
uv run media-render brief BRIEF_ID [--look editorial] [--force]            # run the job now
uv run media-render batch GENERATION_BATCH_ID                              # queue a whole batch
```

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
## Outcome tracking (virality brief V3)

`src/media/outcomes/` turns every published post into 1 h, 24 h and 72 h metric snapshots and, at 72 h, a lift label
against the creator's own baseline. Definitions are in `outcomes/labels.py`:

- `lift_views = ln(views_72h + 1) − ln(median views_72h of the account's last 20 short-form posts + 1)`
- `lift_shares` and `lift_installs`: the same on shares per view and installs per 1,000 views (pseudo-counts keep zeros finite)
- `is_hit = lift_views > ln 2` (more than double the creator's normal). Fewer than 5 baseline posts: no label (nulls).

| Job | What it does |
| --- | --- |
| `pull.metrics` | Reads one post at one horizon from the platform, writes `metric_snapshots`. Resolves `platform_post_id` from the post URL if missing. The 72 h pull waits (retries) until the platform reports views, then queues `compute.outcome`. |
| `compute.baseline` | Daily per connected account: lists its ~40 recent posts, swaps in our own 72 h snapshots where we tracked a post, writes a `creator_baselines` row (`details.purpose = 'daily'`). |
| `compute.outcome` | Picks the daily candidates published *before* the post (not the post itself), writes that exact window as a `'label'` baseline row, then the `post_outcomes` row pointing at it. Runs once per post per `label_version`. |

`uv run media-outcomes sweep` enqueues whatever is due (dedupe keys make it safe to run often; keys whose job failed in
the last 6 hours are skipped). Run it every 10 to 15 minutes from cron, or as a process with `--loop 600`. The 72 h label
lands within the 75 h target as long as the sweep runs at least hourly.

Readers use the `post_outcome_labels` view: newest label per post joined to its assignment, brief, variant, experiment arm
and prediction.

Platforms (`outcomes/platforms/`):

| Platform | API | Scopes | Notes |
| --- | --- | --- | --- |
| YouTube | Data API v3 `videos.list` + Analytics API `reports` | `youtube.readonly`, `yt-analytics.readonly` | Views are near real time; shares and watch time come from Analytics, which lags a day or more, so early snapshots have none. Shorts = up to 180 s. |
| Instagram | Instagram API with Instagram Login, `/{media}/insights` | `instagram_business_basic`, `instagram_business_manage_insights` | Meta says insights can lag up to 48 h and return an empty list until ready. Post URLs carry a shortcode, so the id is matched against the account's recent media. |
| TikTok | Display API `/v2/video/query/`, `/v2/video/list/` | `video.list` | Views, likes, comments, shares only. Access tokens last 24 h; refresh tokens may rotate and are saved immediately. |

Tokens are read from `social_accounts.*_token_enc` (AES-GCM, `TOKEN_ENCRYPTION_KEY`, **no associated data**: whoever
stores them must encrypt with `aad = ""`). An expired token is refreshed once; a failed refresh sets `revoked_at`, fails
the job and stops polling that account until the creator reconnects.

Accounts the creator portal connects in mock mode (`platform_account_id` starting `mock_`) always get fake data, even
with real APIs on. Without developer apps or creator tokens, set `OUTCOMES_FAKE_PLATFORMS=1`: every platform call returns deterministic
fake numbers, so seed a published post, run `media-outcomes sweep` and `media-worker --once`, and read the label from
`post_outcome_labels`.

Known limits: a baseline post we did not track counts with its current lifetime views, which is a little above its 72 h
views, so early labels lean conservative until enough of the creator's posts are tracked. Posts without a connected
account (manual screenshots) are not polled here.

## Experiment framework and weekly report (virality brief V5)

Proves or disproves the scorer on live campaigns: half the brief slots are picked by the model, half at random among
rubric-passing candidates, and the weekly report compares hit rates.

**Arms.** The selector (brief V4, `media.scoring`) decides each selected variant's `selection_arm`
(`model` / `random` / `explore`) with a seeded RNG and records the seed under `generation_batches.params.selection`.
From there the database keeps it honest (migration `*_experiment_reports.sql`): briefs and assignments inherit the
arm on insert, an insert whose arm contradicts its parent is refused, and none of the three columns can change once
set. So the arm logged when a brief is issued is the arm the report analyses.

**Statistics** (`experiments/stats.py`, pure and unit-tested against a hand calculation):

- primary metric: hit rate (`is_hit` from V3), model vs random; `explore` slots are reported on their own;
- secondary: mean lift capped at the pooled 99th percentile (one cap for both arms), shares-per-view lift, installs lift;
- CUPED with a pre-period covariate per account (hit rate and mean lift of its earliest stored baseline window),
  theta pooled over both arms; posts without one are left unadjusted;
- every interval is cluster-robust by creator (CR1), since one creator's posts are correlated;
- calibration buckets (brief band, or predicted-lift tertiles), Spearman, the 10 biggest misses with their hooks,
  hit rate by week and month, and the funnel per arm (briefs issued, taken, posted, labeled), which warns when
  creators post one arm noticeably more often than the other.

The verdict follows the design doc: too early below 100 posts in the smaller arm; "model ahead" / "model behind" when
the 95% interval excludes zero; "no gap, stop investing in the trained scorer" at 600 posts per arm with the interval
still covering zero.

**Running it.**

| Command / job | What it does |
| --- | --- |
| `uv run media-experiments sweep [--loop 3600]` | Creates the pooled `pilot: model vs random` experiment (all campaigns) and one experiment per campaign that has random slots, then enqueues `report.experiment` for each running experiment whose report for the latest Monday 00:00 UTC is missing. Idempotent; run hourly. |
| `report.experiment` | Builds the report cumulative to `period_end` and appends it to `experiment_reports` (`metrics` jsonb + `markdown`). Only posts published and labels computed before `period_end` count, so re-running a past week gives the same numbers. |
| `uv run media-experiments report <experiment_id> [--period-end ISO] [--no-store]` | One report now, printed as markdown. |

The pooled report is the one that answers "does the model work"; per-campaign reports are too small to read alone and
are there for the brand dashboard. `experiment_reports` rows with `org_id` null (the pooled report) are admin-only.

Known limits: the CUPED covariate comes from ~20 public view counts per account, and in simulation it removes only a
few percent of variance because lift already subtracts the creator's median, so plan on the no-CUPED sample size
(about 480 posts per arm for 15% -> 22%) until real pilot data shows otherwise. Intervals are normal-approximation
and optimistic with fewer than about 20 creators; the report warns when that applies.
