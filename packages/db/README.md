# @clipping/db

Postgres schema (Supabase), job queue and storage-key helpers shared by the web app and the media service.

- `supabase/migrations/` — the schema, in order. Never edit a migration that has run anywhere; add a new one.
- `src/queue.ts` — `enqueueJob` / `getJob` / `waitForJob` over the SQL queue functions.
- `src/storage-keys.ts` — R2 object key layout (mirrored in `services/media/src/media/storage.py`).
- `test/supabase-stub.sql` + `scripts/test-reset.sh` — apply the migrations to plain Postgres + pgvector for tests.

## Rules every workstream follows

1. **Every table has `org_id` and RLS.** Exceptions are the account tables (`orgs`, `profiles`, `memberships`) and
   platform-wide learning tables (`public_videos`, `patterns`, `model_versions`, `bandit_arms`), which only admins read.
   Child rows reference their parent with a composite `(id, org_id)` foreign key, so a row can never point into another org.
2. **Reads go through RLS; writes go through the server.** Pages read with the user's Supabase client. Writes happen in
   route handlers / server actions (`getPool()`, which bypasses RLS) after checking the caller, or in the media worker.
   The few direct user writes allowed by policy are listed at the end of `*_rls.sql`.
3. **Append-only tables** (`payout_ledger`, `metric_snapshots`, `conversion_events`, `link_clicks`, `predictions`,
   `post_outcomes`, `account_vetting`, `creator_baselines`, `review_decisions`, `dup_checks`, `audit_log`) reject
   UPDATE and DELETE. Correct a mistake by inserting a new row (for money: a `reversed` entry).
4. **Money is integer cents**, balances are computed from `payout_ledger` (see the `creator_balances` view).
5. **OAuth tokens** are stored encrypted (`*_enc bytea`, AES-256-GCM, `TOKEN_ENCRYPTION_KEY`) and end users cannot select them.
6. **Enums shared with code** are defined in `packages/contracts/schemas/contracts.schema.json`; a test fails if a
   Postgres enum drifts from it.
7. **Embeddings** live in one `embeddings` table with an untyped `vector` column. Add a partial HNSW index per
   `(kind, model)` when you need nearest-neighbour search (example in `*_learning.sql`).

## The learning chain

```
source_videos → moments → hooks ┐
                                ├→ variants → predictions (score() output, stored before posting)
                                └→ briefs → assignments → submissions → posts → metric_snapshots
                                                                             → conversion_events
                                                                             → post_outcomes (lift, hit) ← creator_baselines
```

Every number the learning loop trains on traces back to the hook, format and creator that produced it.
`variants.selection_arm` / `briefs.experiment_arm` / `assignments.experiment_arm` record whether a slot was filled by the
model, at random, or by exploration, for the online test in the virality model design.

## Job queue

`jobs` table + SQL functions (`enqueue_job`, `claim_jobs`, `heartbeat_job`, `complete_job`, `fail_job`). Only the service
role / database owner may call them. Claiming uses `FOR UPDATE SKIP LOCKED`; expired leases are retried; retryable failures
back off exponentially until `max_attempts`, then become `dead`. `dedupe_key` keeps one live job per key.
Job types and payload schemas live in `packages/contracts/schemas/jobs.registry.json`.

## Commands

```bash
pnpm --filter @clipping/db supabase start         # local Supabase (Docker), applies migrations + seed
pnpm --filter @clipping/db supabase db reset      # re-apply from scratch
pnpm --filter @clipping/db supabase migration new <name>
pnpm --filter @clipping/db gen:types              # regenerate src/database.types.ts from the local DB
DATABASE_URL=postgres://postgres@localhost:5432/clipping_test pnpm db:test-reset   # plain Postgres, for tests
```
