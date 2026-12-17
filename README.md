# Clipping platform

One brand upload becomes 30 to 50 distinct, scored creative briefs. Vetted creators film and post them from their own
accounts, results flow back, and the system learns which hooks, formats and creators produce installs.

This repo is the **foundation** (workstream 1 of the build plan): the monorepo, the shared data model and contracts,
the job queue, storage, auth with three roles, and CI. Every other workstream builds on the interfaces below.

```
apps/web            Next.js 16 (App Router) on Vercel: brand, creator and admin dashboards; API routes
services/media      Python 3.12: FastAPI API + Postgres job worker for video/ML work (FFmpeg, Whisper, LLM calls)
packages/db         Supabase Postgres schema (migrations, RLS), job-queue client, R2 key layout
packages/contracts  JSON Schema source of truth → generated TypeScript + Pydantic types
```

```
 browser ──signed PUT──▶ Cloudflare R2 ◀──────────── services/media (worker)
    │                                                     ▲   │
    ▼                                                     │   │ claim / complete
 apps/web (Vercel) ── enqueue_job() ──▶ Postgres (Supabase: auth, RLS, pgvector, jobs table)
```

## Run it locally

Prerequisites: Node 22, pnpm 10 (`corepack enable`), [uv](https://docs.astral.sh/uv/), Docker (for local Supabase).

```bash
pnpm install
cp .env.example .env                         # one .env at the root serves web and media

# 1. Database + auth: local Supabase applies every migration
pnpm --filter @clipping/db supabase start    # prints API URL, anon key and DB URL: copy them into .env

# 2. Storage: either real R2 keys in .env, or a local S3 stand-in
docker run -d -p 9000:9000 -e MINIO_ROOT_USER=test -e MINIO_ROOT_PASSWORD=testtest minio/minio server /data
#   then in .env: S3_ENDPOINT_URL=http://127.0.0.1:9000  R2_ACCESS_KEY_ID=test  R2_SECRET_ACCESS_KEY=testtest
#   and create the bucket (clipping-media) in the MinIO console or with `aws s3 mb`.

# 3. Apps
pnpm dev                                     # web on http://localhost:3000
cd services/media && uv sync && uv run media-worker   # in another terminal
```

Sign up at `/signup` as a brand or a creator (local Supabase skips email confirmation). To get the admin dashboard,
promote yourself in SQL (Supabase Studio at http://127.0.0.1:54323):
`update public.profiles set platform_role = 'admin' where email = 'you@example.com';`
Then `/admin` → **Send test job** proves web → queue → media worker → web.

### Tests

```bash
pnpm build && pnpm lint && pnpm typecheck && pnpm test                 # unit tests, no services needed
cd services/media && uv run ruff check . && uv run mypy && uv run pytest

# Integration (what CI runs): plain Postgres 16/17 + pgvector, S3 stand-in on :9000
export DATABASE_URL=postgres://postgres:postgres@localhost:5432/clipping_test
pnpm db:test-reset                                        # throwaway DB with all migrations
pnpm --filter @clipping/db test                           # schema, RLS, append-only, queue (19 tests)
MEDIA_DB_TESTS=1 uv run --project services/media pytest    # worker against the real queue
E2E=1 S3_ENDPOINT_URL=http://127.0.0.1:9000 R2_ACCESS_KEY_ID=test R2_SECRET_ACCESS_KEY=test \
  pnpm --filter @clipping/web test                        # job round trip + upload end to end
```

## Creator portal (workstream 5)

Creators sign up, fill in a profile (niches, country, minimum rate), connect their own Instagram (Creator or Business),
TikTok and YouTube accounts by OAuth, and get vetted automatically by the `compute.vetting` job. Vetted creators pick
briefs from `/creator/briefs`, upload their cut, and once review approves it they preview the exact cut, caption and
disclosure and tap **Approve this post** for one of their own accounts. Phase 1: they then post by hand and paste the
link. Nothing is posted without that approval, and per-account daily caps (3 Instagram, 2 TikTok, 2 YouTube) apply.
Admins override tiers with a logged reason at `/admin/creators`.

Without platform keys, set `OAUTH_MODE=mock`: each "Connect" button opens a local stand-in sign-in page where you type
any handle, and the vetting job uses synthetic stats for it (a handle containing `bot` fails vetting). Code lives in
`apps/web/src/lib/creator/`, `apps/web/src/app/creator/`, and `services/media/src/media/{vetting,social}.py`.

## Interfaces other workstreams build on

| Interface | Where | Used for |
| --- | --- | --- |
| Data model (40 tables, RLS) | `packages/db/supabase/migrations`, rules in `packages/db/README.md` | Everything. Learning chain: source_video → moment → hook → variant → brief → assignment → post → metrics / conversions / outcomes |
| Contracts | `packages/contracts/schemas/*.json` → `@clipping/contracts`, `clipping_contracts` | Enums, job payloads, `VariantSpec` → `ScoreResult` (the `score()` interface), `BriefContent`, upload API |
| Job queue | `enqueueJob()` in `@clipping/db`; `@handler("type")` in `services/media` | All slow work. Types already registered: `ingest.video`, `find.moments`, `extract.features`, `generate.briefs`, `fingerprint.submission`, `pull.metrics`, `compute.outcome`, `compute.vetting` |
| Storage | `R2_KEY` (TS) / `R2Key` (Python), `presignPut/presignGet`, `media.storage` | Source videos, creator cuts, renders, model artifacts, all under `orgs/{org_id}/…` |
| Auth and roles | `getSessionUser()`, `requireRole()`, `requireApiRole()` in `apps/web/src/lib/auth.ts` | Brand, creator, admin dashboards; signup trigger creates profile + org (+ creator row) |
| Token encryption | `apps/web/src/lib/crypto.ts`, `media.crypto` | OAuth tokens for connected social accounts (same format both sides) |

Change a contract only with a note to the threads that depend on it.

## Brand dashboard (workstream 4)

`/brand` → brand profile (onboarding) → campaigns. A campaign moves **draft → funded → active ⇄ paused** (or draft → cancelled):

- **Draft**: terms are editable (budget, CPM, install and trial bonus, cap per post, platforms, audience, dates, destination, MMP).
  Upload source videos (direct to R2 with a progress bar); when ingest finishes, **Write briefs** queues `generate.briefs`.
- **Fund**: Stripe Checkout for the budget. The campaign turns `funded` when Stripe reports the session paid, by webhook or on
  the success redirect (both idempotent; the invoice must match org, campaign, session, amount and currency). Terms lock.
  Without Stripe keys, set `PAYMENTS_DEV_BYPASS=1` locally to simulate payment.
- **Briefs**: approve, reject or edit (creative fields only; validated against `BriefContent`; old content kept in `audit_log`).
  A brief is `approved` until launch and `open` (visible to creators) while the campaign is active; pausing moves open briefs
  back to approved. Briefs a creator already took cannot be changed.
- **Results**: per post (latest snapshot views, a views-over-time line, clicks, installs, trials, creator earnings), rolled up by
  creator and by hook type, plus budget left (paid invoices minus ledger earnings).

Code: `apps/web/src/lib/brand/*` (logic, every query scoped to the caller's brand org) and `apps/web/src/app/brand/**` (pages and
server actions). Tests: `src/lib/brand/*.test.ts` (unit) and `test/brand.test.ts` (database, runs with `E2E=1`).

## Accounts and keys still needed

Everything comes in through environment variables (`.env` locally; Vercel and the media host's dashboards in
production). Nothing secret is committed.

| Service | What to create | Variables |
| --- | --- | --- |
| Supabase | A project (Postgres 17). Enable the `vector` extension (Database → Extensions). Auth → URL configuration: site URL and `https://<domain>/auth/callback` | `NEXT_PUBLIC_SUPABASE_URL`, `NEXT_PUBLIC_SUPABASE_ANON_KEY`, `DATABASE_URL` (transaction pooler URL for Vercel) |
| Cloudflare R2 | A bucket `clipping-media` and an API token with Object Read & Write on it. Add the CORS rule below | `R2_ACCOUNT_ID`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`, `R2_BUCKET` |
| Anthropic | An API key with a monthly spend cap | `ANTHROPIC_API_KEY` |
| Vercel | A project importing this repo, root directory `apps/web` (framework Next.js) | the web variables above |
| Stripe | An account with Connect (Express) enabled; test mode keys are enough to start. Add a webhook endpoint `https://<domain>/api/stripe/webhook` for `checkout.session.completed`, `checkout.session.async_payment_succeeded`, `checkout.session.async_payment_failed` and `checkout.session.expired` (locally: `stripe listen --forward-to localhost:3000/api/stripe/webhook`) | `STRIPE_SECRET_KEY`, `STRIPE_WEBHOOK_SECRET`, `NEXT_PUBLIC_STRIPE_PUBLISHABLE_KEY` |
| Media host | Fly.io or Modal (build plan); runs `services/media/Dockerfile` twice: `media-api` and `media-worker` | `DATABASE_URL`, `R2_*`, `ANTHROPIC_API_KEY`, `TOKEN_ENCRYPTION_KEY`, `YOUTUBE_API_KEY` |
| (generate yourself) | `openssl rand -base64 32` | `TOKEN_ENCRYPTION_KEY` (same value in web and media) |

Apply the schema to the hosted project with `pnpm --filter @clipping/db supabase link --project-ref <ref>` then
`pnpm --filter @clipping/db supabase db push`.

R2 CORS (bucket → Settings → CORS), so browsers can PUT to signed URLs:

```json
[{ "AllowedOrigins": ["http://localhost:3000", "https://<your-domain>"], "AllowedMethods": ["PUT", "GET", "HEAD"],
   "AllowedHeaders": ["content-type"], "MaxAgeSeconds": 3600 }]
```
