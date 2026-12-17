-- Measurement: metric snapshots, tracking links, clicks, promo codes, conversion events, post outcomes.
-- Snapshots are points in time and are never overwritten.

create type public.metric_source as enum ('api', 'screenshot', 'manual');
create type public.conversion_source as enum ('appsflyer', 'adjust', 'branch', 'revenuecat', 'promo_code', 'redirect', 'webhook', 'manual');

create table public.metric_snapshots (
  id uuid primary key default gen_random_uuid(),
  org_id uuid not null,
  post_id uuid not null,
  -- null for ad-hoc pulls; one row per scheduled horizon.
  horizon public.metric_horizon,
  captured_at timestamptz not null default now(),
  views bigint,
  reach bigint,
  likes bigint,
  comments bigint,
  shares bigint,
  saves bigint,
  avg_watch_s double precision,
  completion_rate double precision check (completion_rate is null or completion_rate between 0 and 1),
  skip_rate_3s double precision check (skip_rate_3s is null or skip_rate_3s between 0 and 1),
  source public.metric_source not null default 'api',
  raw jsonb not null default '{}'::jsonb,
  created_at timestamptz not null default now(),
  foreign key (post_id, org_id) references public.posts (id, org_id) on delete cascade
);
create unique index metric_snapshots_post_horizon_uq on public.metric_snapshots (post_id, horizon) where horizon is not null;
create index metric_snapshots_post_idx on public.metric_snapshots (post_id, captured_at);

create table public.tracking_links (
  id uuid primary key default gen_random_uuid(),
  org_id uuid not null,
  campaign_id uuid not null,
  assignment_id uuid,
  code text not null unique check (code ~ '^[A-Za-z0-9_-]{4,32}$'),
  destination_url text not null,
  created_at timestamptz not null default now(),
  unique (id, org_id),
  foreign key (campaign_id, org_id) references public.campaigns (id, org_id) on delete cascade,
  foreign key (assignment_id, org_id) references public.assignments (id, org_id) on delete set null (assignment_id)
);

create table public.link_clicks (
  id bigint generated always as identity primary key,
  org_id uuid not null,
  tracking_link_id uuid not null,
  clicked_at timestamptz not null default now(),
  ip_hash text,
  user_agent_hash text,
  country text,
  referrer text,
  foreign key (tracking_link_id, org_id) references public.tracking_links (id, org_id) on delete cascade
);
create index link_clicks_link_idx on public.link_clicks (tracking_link_id, clicked_at);

create table public.promo_codes (
  id uuid primary key default gen_random_uuid(),
  org_id uuid not null,
  campaign_id uuid not null,
  assignment_id uuid,
  code text not null,
  created_at timestamptz not null default now(),
  unique (id, org_id),
  unique (campaign_id, code),
  foreign key (campaign_id, org_id) references public.campaigns (id, org_id) on delete cascade,
  foreign key (assignment_id, org_id) references public.assignments (id, org_id) on delete set null (assignment_id)
);

create table public.conversion_events (
  id uuid primary key default gen_random_uuid(),
  org_id uuid not null,
  campaign_id uuid not null,
  event_type public.conversion_event_type not null,
  source public.conversion_source not null,
  -- Provider's event id; (source, external_id) makes webhook retries idempotent.
  external_id text,
  tracking_link_id uuid,
  promo_code_id uuid,
  assignment_id uuid,
  post_id uuid,
  occurred_at timestamptz not null,
  value_cents bigint,
  currency char(3),
  raw jsonb not null default '{}'::jsonb,
  received_at timestamptz not null default now(),
  unique (source, external_id),
  foreign key (campaign_id, org_id) references public.campaigns (id, org_id) on delete cascade,
  foreign key (tracking_link_id, org_id) references public.tracking_links (id, org_id) on delete set null (tracking_link_id),
  foreign key (promo_code_id, org_id) references public.promo_codes (id, org_id) on delete set null (promo_code_id),
  foreign key (assignment_id, org_id) references public.assignments (id, org_id) on delete set null (assignment_id),
  foreign key (post_id, org_id) references public.posts (id, org_id) on delete set null (post_id)
);
create index conversion_events_campaign_idx on public.conversion_events (campaign_id, occurred_at);
create index conversion_events_post_idx on public.conversion_events (post_id);

-- Lift labels (virality model): lift = log(views_72h) - log(creator median views_72h). Hit = lift > log(2).
create table public.post_outcomes (
  id uuid primary key default gen_random_uuid(),
  org_id uuid not null,
  post_id uuid not null,
  baseline_id uuid references public.creator_baselines (id) on delete set null,
  horizon public.metric_horizon not null default '72h',
  views bigint,
  lift_views double precision,
  lift_shares double precision,
  lift_installs double precision,
  is_hit boolean,
  label_version text not null default 'v1',
  computed_at timestamptz not null default now(),
  foreign key (post_id, org_id) references public.posts (id, org_id) on delete cascade
);
create index post_outcomes_post_idx on public.post_outcomes (post_id, computed_at desc);

create trigger metric_snapshots_append_only before update or delete on public.metric_snapshots for each row execute function public.forbid_mutation();
create trigger link_clicks_append_only before update or delete on public.link_clicks for each row execute function public.forbid_mutation();
create trigger conversion_events_append_only before update or delete on public.conversion_events for each row execute function public.forbid_mutation();
create trigger post_outcomes_append_only before update or delete on public.post_outcomes for each row execute function public.forbid_mutation();
