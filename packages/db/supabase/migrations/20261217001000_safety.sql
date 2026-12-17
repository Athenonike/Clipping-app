-- Safety: review decisions, duplicate checks, fraud flags, audit log.

create type public.review_decision as enum ('approved', 'changes_requested', 'rejected', 'overridden');
create type public.fraud_severity as enum ('low', 'medium', 'high');
create type public.fraud_status as enum ('open', 'cleared', 'confirmed');

create table public.review_decisions (
  id uuid primary key default gen_random_uuid(),
  org_id uuid not null references public.orgs (id) on delete cascade,
  subject_type text not null check (subject_type in ('brief', 'submission', 'post', 'social_account', 'payout')),
  subject_id uuid not null,
  decision public.review_decision not null,
  reason text,
  checklist jsonb not null default '{}'::jsonb,
  decided_by uuid references auth.users (id) on delete set null,
  created_at timestamptz not null default now()
);
create index review_decisions_subject_idx on public.review_decisions (subject_type, subject_id, created_at desc);

create table public.dup_checks (
  id uuid primary key default gen_random_uuid(),
  org_id uuid not null,
  submission_id uuid not null,
  compared_type text not null check (compared_type in ('submission', 'post', 'public_video')),
  compared_id uuid not null,
  method text not null check (method in ('video_phash', 'audio_fingerprint', 'embedding')),
  similarity double precision not null,
  threshold double precision not null,
  passed boolean not null,
  created_at timestamptz not null default now(),
  foreign key (submission_id, org_id) references public.submissions (id, org_id) on delete cascade
);
create index dup_checks_submission_idx on public.dup_checks (submission_id);

create table public.fraud_flags (
  id uuid primary key default gen_random_uuid(),
  org_id uuid not null,
  post_id uuid,
  creator_id uuid references public.creators (id) on delete cascade,
  kind text not null,
  severity public.fraud_severity not null default 'medium',
  details jsonb not null default '{}'::jsonb,
  -- Any open flag holds the related payout until a human clears it.
  status public.fraud_status not null default 'open',
  resolved_by uuid references auth.users (id) on delete set null,
  resolved_at timestamptz,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  foreign key (post_id, org_id) references public.posts (id, org_id) on delete cascade,
  check (post_id is not null or creator_id is not null)
);
create index fraud_flags_open_idx on public.fraud_flags (status) where status = 'open';

create table public.audit_log (
  id bigint generated always as identity primary key,
  org_id uuid references public.orgs (id) on delete set null,
  actor_id uuid references auth.users (id) on delete set null,
  action text not null,
  subject_type text,
  subject_id uuid,
  data jsonb not null default '{}'::jsonb,
  created_at timestamptz not null default now()
);
create index audit_log_subject_idx on public.audit_log (subject_type, subject_id);

create trigger review_decisions_append_only before update or delete on public.review_decisions for each row execute function public.forbid_mutation();
create trigger dup_checks_append_only before update or delete on public.dup_checks for each row execute function public.forbid_mutation();
create trigger audit_log_append_only before update or delete on public.audit_log for each row execute function public.forbid_mutation();
create trigger fraud_flags_updated_at before update on public.fraud_flags for each row execute function public.set_updated_at();
