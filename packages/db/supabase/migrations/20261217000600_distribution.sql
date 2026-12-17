-- Distribution: assignments (brief -> creator), submissions (the creator's cut), posts.
-- Brand-side rows carry the brand's org_id; creator_id links them to the creator.

create type public.assignment_status as enum ('offered', 'accepted', 'declined', 'cut_submitted', 'approved', 'posted', 'cancelled', 'expired');
create type public.submission_status as enum ('uploaded', 'checking', 'needs_review', 'approved', 'changes_requested', 'rejected');
create type public.publish_method as enum ('manual', 'api');
create type public.publish_status as enum ('pending', 'published', 'failed', 'removed');

create table public.assignments (
  id uuid primary key default gen_random_uuid(),
  org_id uuid not null,
  campaign_id uuid not null,
  brief_id uuid not null,
  creator_id uuid not null references public.creators (id) on delete restrict,
  social_account_id uuid references public.social_accounts (id) on delete set null,
  status public.assignment_status not null default 'offered',
  experiment_arm public.experiment_arm,
  offered_at timestamptz not null default now(),
  accepted_at timestamptz,
  due_at timestamptz,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  unique (id, org_id),
  unique (brief_id, creator_id),
  foreign key (campaign_id, org_id) references public.campaigns (id, org_id) on delete cascade,
  foreign key (brief_id, org_id) references public.briefs (id, org_id) on delete cascade
);
create index assignments_creator_idx on public.assignments (creator_id, status);
create index assignments_campaign_idx on public.assignments (campaign_id);

create table public.submissions (
  id uuid primary key default gen_random_uuid(),
  org_id uuid not null,
  assignment_id uuid not null,
  creator_id uuid not null references public.creators (id) on delete restrict,
  r2_key text not null unique,
  bytes bigint,
  duration_s numeric(10, 3),
  status public.submission_status not null default 'uploaded',
  video_phash text,
  audio_fingerprint text,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  unique (id, org_id),
  foreign key (assignment_id, org_id) references public.assignments (id, org_id) on delete cascade
);
create index submissions_assignment_idx on public.submissions (assignment_id);

create table public.posts (
  id uuid primary key default gen_random_uuid(),
  org_id uuid not null,
  assignment_id uuid not null,
  submission_id uuid,
  creator_id uuid not null references public.creators (id) on delete restrict,
  social_account_id uuid references public.social_accounts (id) on delete set null,
  platform public.platform not null,
  url text,
  platform_post_id text,
  posted_at timestamptz,
  publish_method public.publish_method not null default 'manual',
  publish_status public.publish_status not null default 'pending',
  disclosure_verified boolean,
  ownership_verified boolean,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  unique (id, org_id),
  unique (platform, platform_post_id),
  foreign key (assignment_id, org_id) references public.assignments (id, org_id) on delete cascade,
  foreign key (submission_id, org_id) references public.submissions (id, org_id) on delete set null (submission_id)
);
create index posts_creator_idx on public.posts (creator_id);
create index posts_assignment_idx on public.posts (assignment_id);

create trigger assignments_updated_at before update on public.assignments for each row execute function public.set_updated_at();
create trigger submissions_updated_at before update on public.submissions for each row execute function public.set_updated_at();
create trigger posts_updated_at before update on public.posts for each row execute function public.set_updated_at();
