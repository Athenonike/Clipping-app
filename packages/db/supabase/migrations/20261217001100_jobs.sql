-- Postgres-backed job queue shared by apps/web (TypeScript) and services/media (Python).
-- Producers call enqueue_job(); workers call claim_jobs() / complete_job() / fail_job() / heartbeat_job().
-- Claiming uses FOR UPDATE SKIP LOCKED, so any number of workers can poll safely.
-- A worker that dies loses its lease after lease_seconds and the job is retried.
-- Payload shapes are defined per job type in packages/contracts/schemas/jobs.registry.json and are
-- validated by the producer (TS) and again by the worker (Pydantic).

create table public.jobs (
  id uuid primary key default gen_random_uuid(),
  type text not null check (type ~ '^[a-z]+(\.[a-z_]+)+$'),
  org_id uuid references public.orgs (id) on delete cascade,
  payload jsonb not null default '{}'::jsonb,
  status public.job_status not null default 'queued',
  priority integer not null default 0,
  attempts integer not null default 0,
  max_attempts integer not null default 5 check (max_attempts >= 1),
  run_at timestamptz not null default now(),
  locked_by text,
  locked_at timestamptz,
  lease_expires_at timestamptz,
  last_error text,
  result jsonb,
  dedupe_key text,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  completed_at timestamptz
);
create index jobs_ready_idx on public.jobs (type, priority desc, run_at) where status = 'queued';
create index jobs_running_lease_idx on public.jobs (lease_expires_at) where status = 'running';
create index jobs_org_idx on public.jobs (org_id, created_at desc);
-- At most one live job per dedupe key; finished jobs don't block a new one.
create unique index jobs_dedupe_live_uq on public.jobs (dedupe_key) where dedupe_key is not null and status in ('queued', 'running');

create trigger jobs_updated_at before update on public.jobs for each row execute function public.set_updated_at();

create or replace function public.enqueue_job(
  p_type text,
  p_payload jsonb,
  p_org_id uuid default null,
  p_run_at timestamptz default now(),
  p_dedupe_key text default null,
  p_max_attempts integer default 5,
  p_priority integer default 0
)
returns uuid
language plpgsql
set search_path = ''
as $$
declare
  v_id uuid;
begin
  insert into public.jobs (type, payload, org_id, run_at, dedupe_key, max_attempts, priority)
  values (p_type, coalesce(p_payload, '{}'::jsonb), p_org_id, coalesce(p_run_at, now()), p_dedupe_key, p_max_attempts, p_priority)
  on conflict (dedupe_key) where dedupe_key is not null and status in ('queued', 'running') do nothing
  returning id into v_id;

  if v_id is null then
    select j.id into v_id from public.jobs j
    where j.dedupe_key = p_dedupe_key and j.status in ('queued', 'running');
  else
    perform pg_notify('jobs', p_type);
  end if;
  return v_id;
end;
$$;

create or replace function public.claim_jobs(
  p_worker text,
  p_types text[],
  p_limit integer default 1,
  p_lease_seconds integer default 300
)
returns setof public.jobs
language plpgsql
set search_path = ''
as $$
begin
  -- Jobs whose worker vanished after the last allowed attempt are dead.
  update public.jobs j
     set status = 'dead', last_error = coalesce(j.last_error, 'lease expired'), locked_by = null,
         locked_at = null, lease_expires_at = null, completed_at = now()
   where j.status = 'running' and j.lease_expires_at < now() and j.attempts >= j.max_attempts
     and j.type = any (p_types);

  return query
  with picked as (
    select j.id from public.jobs j
     where j.type = any (p_types)
       and ((j.status = 'queued' and j.run_at <= now())
            or (j.status = 'running' and j.lease_expires_at < now()))
     order by j.priority desc, j.run_at
     limit greatest(p_limit, 0)
     for update skip locked
  )
  update public.jobs j
     set status = 'running',
         attempts = j.attempts + 1,
         locked_by = p_worker,
         locked_at = now(),
         lease_expires_at = now() + make_interval(secs => p_lease_seconds)
    from picked
   where j.id = picked.id
  returning j.*;
end;
$$;

create or replace function public.heartbeat_job(p_id uuid, p_worker text, p_lease_seconds integer default 300)
returns boolean
language sql
set search_path = ''
as $$
  with u as (
    update public.jobs set lease_expires_at = now() + make_interval(secs => p_lease_seconds)
     where id = p_id and locked_by = p_worker and status = 'running'
    returning 1
  )
  select exists (select 1 from u);
$$;

create or replace function public.complete_job(p_id uuid, p_worker text, p_result jsonb default null)
returns boolean
language sql
set search_path = ''
as $$
  with u as (
    update public.jobs
       set status = 'succeeded', result = p_result, completed_at = now(),
           locked_by = null, locked_at = null, lease_expires_at = null
     where id = p_id and locked_by = p_worker and status = 'running'
    returning 1
  )
  select exists (select 1 from u);
$$;

-- Retryable failures go back to 'queued' with exponential backoff (10s, 20s, 40s ... capped at 1h)
-- until max_attempts, then 'dead'. Non-retryable failures go straight to 'failed'.
create or replace function public.fail_job(
  p_id uuid,
  p_worker text,
  p_error text,
  p_retryable boolean default true,
  p_retry_in_seconds integer default null
)
returns public.job_status
language plpgsql
set search_path = ''
as $$
declare
  v_status public.job_status;
begin
  update public.jobs j
     set status = case
           when not p_retryable then 'failed'::public.job_status
           when j.attempts >= j.max_attempts then 'dead'::public.job_status
           else 'queued'::public.job_status
         end,
         run_at = case
           when p_retryable and j.attempts < j.max_attempts
             then now() + make_interval(secs => coalesce(p_retry_in_seconds, least(3600, 10 * power(2, j.attempts - 1)::integer)))
           else j.run_at
         end,
         last_error = left(p_error, 4000),
         completed_at = case when not p_retryable or j.attempts >= j.max_attempts then now() else null end,
         locked_by = null, locked_at = null, lease_expires_at = null
   where j.id = p_id and j.locked_by = p_worker and j.status = 'running'
  returning j.status into v_status;
  return v_status;
end;
$$;

-- Only trusted server code (service role) may touch the queue.
revoke all on function public.enqueue_job(text, jsonb, uuid, timestamptz, text, integer, integer) from public, anon, authenticated;
revoke all on function public.claim_jobs(text, text[], integer, integer) from public, anon, authenticated;
revoke all on function public.heartbeat_job(uuid, text, integer) from public, anon, authenticated;
revoke all on function public.complete_job(uuid, text, jsonb) from public, anon, authenticated;
revoke all on function public.fail_job(uuid, text, text, boolean, integer) from public, anon, authenticated;
grant execute on function public.enqueue_job(text, jsonb, uuid, timestamptz, text, integer, integer) to service_role;
grant execute on function public.claim_jobs(text, text[], integer, integer) to service_role;
grant execute on function public.heartbeat_job(uuid, text, integer) to service_role;
grant execute on function public.complete_job(uuid, text, jsonb) to service_role;
grant execute on function public.fail_job(uuid, text, text, boolean, integer) to service_role;
