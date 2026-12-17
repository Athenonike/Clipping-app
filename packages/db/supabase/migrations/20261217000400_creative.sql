-- Creative: generation batches, hooks, variants, predictions, briefs.
-- Learning chain: source_video -> moment -> hook -> variant -> brief -> assignment -> post -> metric_snapshot / conversion_event.

create type public.variant_status as enum ('candidate', 'selected', 'discarded');
create type public.brief_status as enum ('draft', 'approved', 'rejected', 'open', 'closed');

-- One run of the variation engine over a source video: ~300 candidates in, 30-50 briefs out.
create table public.generation_batches (
  id uuid primary key default gen_random_uuid(),
  org_id uuid not null,
  campaign_id uuid not null,
  source_video_id uuid not null,
  status public.job_status not null default 'queued',
  params jsonb not null default '{}'::jsonb,
  scorer_version text,
  candidate_count integer,
  selected_count integer,
  created_at timestamptz not null default now(),
  completed_at timestamptz,
  unique (id, org_id),
  foreign key (campaign_id, org_id) references public.campaigns (id, org_id) on delete cascade,
  foreign key (source_video_id, org_id) references public.source_videos (id, org_id) on delete cascade
);

create table public.hooks (
  id uuid primary key default gen_random_uuid(),
  org_id uuid not null,
  moment_id uuid not null,
  batch_id uuid,
  text text not null,
  hook_type public.hook_type not null,
  on_screen_text text,
  generator text,
  prompt_version text,
  created_at timestamptz not null default now(),
  unique (id, org_id),
  foreign key (moment_id, org_id) references public.moments (id, org_id) on delete cascade,
  foreign key (batch_id, org_id) references public.generation_batches (id, org_id) on delete set null (batch_id)
);
create index hooks_moment_idx on public.hooks (moment_id);

create table public.variants (
  id uuid primary key default gen_random_uuid(),
  org_id uuid not null,
  campaign_id uuid not null,
  batch_id uuid,
  moment_id uuid not null,
  hook_id uuid not null,
  format public.video_format not null,
  caption_style text,
  caption_text text,
  on_screen_text text,
  length_s numeric(6, 2) not null check (length_s > 0),
  cta_type text,
  platform public.platform,
  status public.variant_status not null default 'candidate',
  -- How the selector filled this slot (online test: model vs random vs explore).
  selection_arm public.experiment_arm,
  selection_rank integer,
  created_at timestamptz not null default now(),
  unique (id, org_id),
  foreign key (campaign_id, org_id) references public.campaigns (id, org_id) on delete cascade,
  foreign key (batch_id, org_id) references public.generation_batches (id, org_id) on delete set null (batch_id),
  foreign key (moment_id, org_id) references public.moments (id, org_id) on delete cascade,
  foreign key (hook_id, org_id) references public.hooks (id, org_id) on delete cascade
);
create index variants_batch_idx on public.variants (batch_id, status);
create index variants_campaign_idx on public.variants (campaign_id);

-- Every score() call is stored before posting, so predicted vs actual can be evaluated by model version.
create table public.predictions (
  id uuid primary key default gen_random_uuid(),
  org_id uuid not null,
  variant_id uuid not null,
  model_version text not null,
  predicted_lift double precision not null,
  uncertainty double precision not null check (uncertainty >= 0),
  hold_3s double precision check (hold_3s is null or hold_3s between 0 and 1),
  installs_per_1k double precision check (installs_per_1k is null or installs_per_1k >= 0),
  band public.predicted_band,
  reasons jsonb not null default '[]'::jsonb,
  rubric jsonb not null default '{}'::jsonb,
  created_at timestamptz not null default now(),
  unique (id, org_id),
  foreign key (variant_id, org_id) references public.variants (id, org_id) on delete cascade
);
create index predictions_variant_idx on public.predictions (variant_id, created_at desc);

create table public.briefs (
  id uuid primary key default gen_random_uuid(),
  org_id uuid not null,
  campaign_id uuid not null,
  variant_id uuid not null unique,
  prediction_id uuid,
  status public.brief_status not null default 'draft',
  -- Validated against the BriefContent contract on write.
  content jsonb not null,
  experiment_arm public.experiment_arm,
  predicted_band public.predicted_band,
  approved_by uuid references auth.users (id) on delete set null,
  approved_at timestamptz,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  unique (id, org_id),
  foreign key (campaign_id, org_id) references public.campaigns (id, org_id) on delete cascade,
  foreign key (variant_id, org_id) references public.variants (id, org_id) on delete cascade,
  foreign key (prediction_id, org_id) references public.predictions (id, org_id) on delete set null (prediction_id)
);
create index briefs_campaign_idx on public.briefs (campaign_id, status);
create index briefs_open_idx on public.briefs (status) where status = 'open';

create trigger briefs_updated_at before update on public.briefs for each row execute function public.set_updated_at();
create trigger predictions_append_only before update or delete on public.predictions for each row execute function public.forbid_mutation();
