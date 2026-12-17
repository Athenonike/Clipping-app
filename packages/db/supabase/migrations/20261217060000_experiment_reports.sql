-- Virality brief V5: experiment integrity and the weekly model-vs-random report.
--
-- 1. The arm a slot was filled by (model / random / explore) is decided once, by the selector, on the variant.
--    Briefs and assignments inherit it on insert, and none of the three can change it afterwards, so the arm
--    logged when a brief is issued is the arm the report analyses.
-- 2. experiments gets one row per campaign under test plus one pooled row (org_id and campaign_id null) for the
--    platform-wide pilot; the partial unique indexes make `media-experiments sweep` idempotent.
-- 3. experiment_reports stores every generated report (append-only), with its numbers as jsonb and a readable
--    markdown rendering.

-- 1a. Fill the arm from the parent row on insert, and refuse an insert whose arm contradicts the parent.
create or replace function public.inherit_experiment_arm()
returns trigger
language plpgsql
set search_path = ''
as $$
declare
  v_parent public.experiment_arm;
begin
  if tg_table_name = 'briefs' then
    select v.selection_arm into v_parent from public.variants v where v.id = new.variant_id and v.org_id = new.org_id;
  else
    select b.experiment_arm into v_parent from public.briefs b where b.id = new.brief_id and b.org_id = new.org_id;
  end if;
  if new.experiment_arm is null then
    new.experiment_arm := v_parent;
  elsif v_parent is not null and new.experiment_arm <> v_parent then
    raise exception '%.experiment_arm (%) does not match its parent''s arm (%)', tg_table_name, new.experiment_arm, v_parent
      using errcode = 'check_violation';
  end if;
  return new;
end $$;

create trigger briefs_inherit_arm before insert on public.briefs
  for each row execute function public.inherit_experiment_arm();
create trigger assignments_inherit_arm before insert on public.assignments
  for each row execute function public.inherit_experiment_arm();

-- 1b. Once set, an arm never changes.
create or replace function public.lock_experiment_arm()
returns trigger
language plpgsql
set search_path = ''
as $$
declare
  v_col text := tg_argv[0];
  v_old text := to_jsonb(old) ->> v_col;
  v_new text := to_jsonb(new) ->> v_col;
begin
  if v_old is not null and v_new is distinct from v_old then
    raise exception '%.% is locked once set (experiment integrity): % -> %', tg_table_name, v_col, v_old, v_new
      using errcode = 'check_violation';
  end if;
  return new;
end $$;

create trigger variants_lock_arm before update of selection_arm on public.variants
  for each row execute function public.lock_experiment_arm('selection_arm');
create trigger briefs_lock_arm before update of experiment_arm on public.briefs
  for each row execute function public.lock_experiment_arm('experiment_arm');
create trigger assignments_lock_arm before update of experiment_arm on public.assignments
  for each row execute function public.lock_experiment_arm('experiment_arm');

-- 2. One experiment per campaign, one pooled experiment per name.
create unique index experiments_campaign_uq on public.experiments (campaign_id) where campaign_id is not null;
create unique index experiments_pooled_name_uq on public.experiments (name) where campaign_id is null and org_id is null;

-- 3. Stored reports.
create table public.experiment_reports (
  id uuid primary key default gen_random_uuid(),
  -- null for the pooled pilot experiment (admins only).
  org_id uuid references public.orgs (id) on delete cascade,
  experiment_id uuid not null references public.experiments (id) on delete cascade,
  period_end timestamptz not null,
  report_version text not null,
  -- Everything the markdown shows, as numbers: arms, CUPED, calibration, misses, funnel, verdict.
  metrics jsonb not null,
  markdown text not null,
  created_at timestamptz not null default now()
);
create index experiment_reports_experiment_idx on public.experiment_reports (experiment_id, period_end desc);

alter table public.experiment_reports enable row level security;
revoke all on public.experiment_reports from anon;
create policy experiment_reports_member_read on public.experiment_reports for select to authenticated
  using (org_id is not null and public.is_org_member(org_id));
create policy experiment_reports_admin_read on public.experiment_reports for select to authenticated
  using (public.is_admin());

create trigger experiment_reports_append_only before update or delete on public.experiment_reports
  for each row execute function public.forbid_mutation();
