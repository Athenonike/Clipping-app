-- Virality brief V2: public corpus and pattern library.
--
-- public_videos holds public Shorts/Reels found through official APIs. Raw API fields (title, caption, url,
-- handle, stats, and anything computed from stats) must be refreshed or purged by raw_expires_at
-- (YouTube: 30 days for unaudited apps). `derived` holds content-only traits computed from the hook text and
-- duration, which we keep after a purge, as we keep video_features labels and embeddings.

alter table public.public_videos
  add column niche text,
  add column source text check (source in ('yt_search', 'yt_channel', 'ig_hashtag_top', 'ig_business_discovery', 'manual')),
  -- (views + 1) / (median views of the same account's other recent posts + 1). Stats-derived, purged with stats.
  add column view_ratio double precision,
  add column derived jsonb not null default '{}'::jsonb,
  add column refreshed_at timestamptz,
  add column purged_at timestamptz;

comment on column public.public_videos.is_viral is
  'true when view_ratio >= 2, false when <= 1.25, null in between, without a baseline, or after a purge';

create index public_videos_account_idx on public.public_videos (platform, account_platform_id);
create index public_videos_niche_idx on public.public_videos (niche, is_viral);

-- One row per weekly pattern build: parameters, corpus counts and the held-out evaluation.
create table public.pattern_builds (
  id uuid primary key default gen_random_uuid(),
  built_at timestamptz not null default now(),
  params jsonb not null default '{}'::jsonb,
  summary jsonb not null default '{}'::jsonb
);

-- A pattern is a conjunction of facets (cluster_key 'hook_type=pov|hook_named_pain'), scoped to one niche or
-- to all niches (niche null). Each build inserts a new version and deactivates the previous one.
alter table public.patterns
  add column niche text,
  add column build_id uuid references public.pattern_builds (id) on delete set null,
  -- n_viral, n_normal, share_viral, share_normal, ratio_ci_low, ratio_ci_high, p_value, q_value, accounts, kind
  add column stats jsonb not null default '{}'::jsonb;
alter table public.patterns drop constraint patterns_cluster_key_version_key;
alter table public.patterns add constraint patterns_niche_key_version_key unique nulls not distinct (niche, cluster_key, version);
create index patterns_active_idx on public.patterns (niche) where active;

-- Which public videos match which active pattern. Rewritten by every build.
create table public.public_video_patterns (
  public_video_id uuid not null references public.public_videos (id) on delete cascade,
  pattern_id uuid not null references public.patterns (id) on delete cascade,
  primary key (public_video_id, pattern_id)
);
create index public_video_patterns_pattern_idx on public.public_video_patterns (pattern_id);

-- API calls made by the corpus collector, for quota (YouTube units per Pacific day) and Instagram's
-- 30 unique hashtags per rolling 7 days. Append-only.
create table public.corpus_api_calls (
  id bigint generated always as identity primary key,
  platform public.platform not null,
  op text not null,
  key text,
  units integer not null default 1,
  called_at timestamptz not null default now()
);
create index corpus_api_calls_idx on public.corpus_api_calls (platform, op, called_at);

alter table public.pattern_builds enable row level security;
alter table public.public_video_patterns enable row level security;
alter table public.corpus_api_calls enable row level security;
create policy pattern_builds_admin_read on public.pattern_builds for select to authenticated using (public.is_admin());
create policy public_video_patterns_admin_read on public.public_video_patterns for select to authenticated using (public.is_admin());
create policy corpus_api_calls_admin_read on public.corpus_api_calls for select to authenticated using (public.is_admin());
