-- Learning: shared feature rows, embeddings, public pattern corpus, model versions, experiments, bandit state.
-- Tables with a nullable org_id hold platform-wide data (public corpus, global models) when org_id is null;
-- only admins and the service role can read those rows.

create type public.feature_subject as enum ('source_video', 'moment', 'hook', 'variant', 'submission', 'post', 'public_video');
create type public.model_kind as enum ('scorer', 'bandit', 'early_signal', 'hook_lm', 'extractor');
create type public.model_stage as enum ('A', 'B', 'C');
create type public.model_status as enum ('shadow', 'live', 'retired');
create type public.experiment_status as enum ('planned', 'running', 'stopped', 'analyzed');

-- Virality brief V1: one extractor, one schema, for our own videos and public examples alike.
create table public.video_features (
  id uuid primary key default gen_random_uuid(),
  org_id uuid references public.orgs (id) on delete cascade,
  subject_type public.feature_subject not null,
  subject_id uuid not null,
  extractor_version text not null,
  hook_type public.hook_type,
  structure text,
  -- Full signal row (hook, transcript, pacing, visual, audio, caption, posting context, account).
  signals jsonb not null default '{}'::jsonb,
  created_at timestamptz not null default now(),
  unique (subject_type, subject_id, extractor_version)
);
create index video_features_org_idx on public.video_features (org_id);

-- Generic embedding store. Dimensions vary by model, so the column is untyped `vector` and each
-- (kind, model) pair that needs ANN search gets its own partial HNSW index with a cast, e.g.
--   create index on public.embeddings using hnsw ((embedding::extensions.vector(1024)) extensions.vector_cosine_ops)
--     where kind = 'hook' and model = 'voyage-3.5';
create table public.embeddings (
  id uuid primary key default gen_random_uuid(),
  org_id uuid references public.orgs (id) on delete cascade,
  subject_type public.feature_subject not null,
  subject_id uuid not null,
  kind text not null check (kind in ('moment', 'hook', 'caption', 'transcript', 'keyframe', 'audio', 'variant_combined', 'video')),
  model text not null,
  dims integer not null check (dims > 0),
  embedding extensions.vector not null,
  created_at timestamptz not null default now(),
  check (extensions.vector_dims(embedding) = dims)
);
create index embeddings_subject_idx on public.embeddings (subject_type, subject_id);
create index embeddings_kind_model_idx on public.embeddings (kind, model);

-- Public viral examples for the pattern library (virality brief V2). Raw API fields expire per platform policy.
create table public.public_videos (
  id uuid primary key default gen_random_uuid(),
  platform public.platform not null,
  platform_video_id text not null,
  account_platform_id text,
  account_handle text,
  url text,
  title text,
  caption text,
  published_at timestamptz,
  stats jsonb not null default '{}'::jsonb,
  fetched_at timestamptz not null default now(),
  -- When raw API fields must be refreshed or purged (YouTube: 30 days for unaudited apps).
  raw_expires_at timestamptz,
  is_viral boolean,
  created_at timestamptz not null default now(),
  unique (platform, platform_video_id)
);
create index public_videos_expiry_idx on public.public_videos (raw_expires_at);

create table public.patterns (
  id uuid primary key default gen_random_uuid(),
  name text not null,
  description text,
  cluster_key text not null,
  version integer not null default 1,
  -- Share among viral posts / share among same-account normal posts.
  viral_ratio double precision,
  hit_rate_4w double precision,
  example_video_ids uuid[] not null default '{}',
  active boolean not null default true,
  created_at timestamptz not null default now(),
  unique (cluster_key, version)
);

create table public.model_versions (
  id uuid primary key default gen_random_uuid(),
  name text not null,
  kind public.model_kind not null,
  stage public.model_stage,
  version text not null,
  artifact_r2_key text,
  params jsonb not null default '{}'::jsonb,
  -- Offline gates: spearman, top10_hit_rate, recall_at_30, calibration buckets.
  metrics jsonb not null default '{}'::jsonb,
  status public.model_status not null default 'shadow',
  promoted_at timestamptz,
  created_at timestamptz not null default now(),
  unique (name, version)
);
create unique index model_versions_one_live_uq on public.model_versions (name) where status = 'live';

create table public.experiments (
  id uuid primary key default gen_random_uuid(),
  org_id uuid references public.orgs (id) on delete cascade,
  campaign_id uuid references public.campaigns (id) on delete cascade,
  name text not null,
  -- e.g. {"random_share": 0.5, "explore_share": 0.2, "primary_metric": "hit_rate", "cuped": true}
  design jsonb not null default '{}'::jsonb,
  status public.experiment_status not null default 'planned',
  started_at timestamptz,
  ended_at timestamptz,
  created_at timestamptz not null default now()
);

-- Thompson-sampling state. This is mutable model state, not a measurement, so it is updated in place.
create table public.bandit_arms (
  id uuid primary key default gen_random_uuid(),
  experiment_id uuid references public.experiments (id) on delete cascade,
  -- e.g. 'pov|green_screen|cluster:42'
  arm_key text not null,
  alpha double precision not null default 1,
  beta double precision not null default 1,
  pulls integer not null default 0,
  reward_sum double precision not null default 0,
  updated_at timestamptz not null default now(),
  unique nulls not distinct (experiment_id, arm_key)
);

create trigger bandit_arms_updated_at before update on public.bandit_arms for each row execute function public.set_updated_at();
