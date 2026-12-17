-- Brands, campaigns and source media (build plan: Brands, Source media).
-- Money is stored in integer cents. Composite (id, org_id) foreign keys keep every child row in its parent's org.

create type public.campaign_status as enum ('draft', 'funded', 'active', 'paused', 'completed', 'cancelled');
create type public.source_video_status as enum ('pending_upload', 'uploaded', 'processing', 'ready', 'failed');
create type public.mmp_provider as enum ('appsflyer', 'adjust', 'branch', 'revenuecat', 'none');

create table public.brands (
  id uuid primary key default gen_random_uuid(),
  org_id uuid not null references public.orgs (id) on delete cascade,
  name text not null,
  website_url text,
  app_category text,
  ios_app_id text,
  android_package text,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  unique (id, org_id)
);
create index brands_org_idx on public.brands (org_id);

create table public.campaigns (
  id uuid primary key default gen_random_uuid(),
  org_id uuid not null,
  brand_id uuid not null,
  name text not null,
  status public.campaign_status not null default 'draft',
  currency char(3) not null default 'USD',
  budget_cents bigint not null default 0 check (budget_cents >= 0),
  cpm_cents integer not null default 0 check (cpm_cents >= 0),
  install_bonus_cents integer not null default 0 check (install_bonus_cents >= 0),
  trial_bonus_cents integer not null default 0 check (trial_bonus_cents >= 0),
  cap_per_post_cents integer check (cap_per_post_cents is null or cap_per_post_cents >= 0),
  platforms public.platform[] not null default '{instagram,tiktok,youtube}',
  target_audience jsonb not null default '{}'::jsonb,
  destination_url text,
  mmp public.mmp_provider not null default 'none',
  starts_at timestamptz,
  ends_at timestamptz,
  created_by uuid references auth.users (id) on delete set null,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  unique (id, org_id),
  foreign key (brand_id, org_id) references public.brands (id, org_id) on delete cascade,
  check (ends_at is null or starts_at is null or ends_at > starts_at)
);
create index campaigns_org_idx on public.campaigns (org_id);
create index campaigns_status_idx on public.campaigns (status);

create table public.source_videos (
  id uuid primary key default gen_random_uuid(),
  org_id uuid not null references public.orgs (id) on delete cascade,
  campaign_id uuid,
  uploaded_by uuid references auth.users (id) on delete set null,
  r2_key text not null unique,
  original_filename text,
  content_type text,
  bytes bigint check (bytes is null or bytes > 0),
  status public.source_video_status not null default 'pending_upload',
  duration_s numeric(10, 3),
  width integer,
  height integer,
  fps numeric(6, 3),
  normalized_r2_key text,
  thumbnail_r2_key text,
  -- Shot boundaries, loudness/motion per second etc. written by ingest (workstream 2).
  analysis jsonb not null default '{}'::jsonb,
  error text,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  unique (id, org_id),
  foreign key (campaign_id, org_id) references public.campaigns (id, org_id) on delete set null (campaign_id)
);
create index source_videos_org_idx on public.source_videos (org_id);
create index source_videos_campaign_idx on public.source_videos (campaign_id);

create table public.transcripts (
  id uuid primary key default gen_random_uuid(),
  org_id uuid not null,
  source_video_id uuid not null unique,
  language text,
  text text not null,
  -- [{ "w": "word", "s": 1.23, "e": 1.48, "p": 0.98 }, ...]
  words jsonb not null default '[]'::jsonb,
  model text,
  created_at timestamptz not null default now(),
  foreign key (source_video_id, org_id) references public.source_videos (id, org_id) on delete cascade
);

create table public.moments (
  id uuid primary key default gen_random_uuid(),
  org_id uuid not null,
  source_video_id uuid not null,
  start_s numeric(10, 3) not null check (start_s >= 0),
  end_s numeric(10, 3) not null,
  topic text,
  reason text,
  energy_score real,
  rank integer,
  created_at timestamptz not null default now(),
  unique (id, org_id),
  foreign key (source_video_id, org_id) references public.source_videos (id, org_id) on delete cascade,
  check (end_s > start_s)
);
create index moments_source_idx on public.moments (source_video_id);

create trigger brands_updated_at before update on public.brands for each row execute function public.set_updated_at();
create trigger campaigns_updated_at before update on public.campaigns for each row execute function public.set_updated_at();
create trigger source_videos_updated_at before update on public.source_videos for each row execute function public.set_updated_at();
