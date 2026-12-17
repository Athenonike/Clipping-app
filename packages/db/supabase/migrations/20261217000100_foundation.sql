-- Foundation: extensions, shared enums, helper functions.
-- Enum values marked [contract] must match packages/contracts/schemas/contracts.schema.json
-- (packages/db/test/schema.test.ts enforces this).

create extension if not exists vector with schema extensions;

-- [contract] enums
create type public.platform as enum ('instagram', 'tiktok', 'youtube');
create type public.platform_role as enum ('brand', 'creator', 'admin');
create type public.hook_type as enum ('curiosity', 'problem', 'pov', 'demo_first', 'challenge', 'comparison', 'reaction', 'list');
create type public.video_format as enum ('talking_head_screen', 'green_screen', 'reaction_split', 'voiceover_broll', 'skit', 'clip_edit');
create type public.metric_horizon as enum ('1h', '6h', '24h', '72h', '7d');
create type public.conversion_event_type as enum ('click', 'install', 'trial', 'purchase', 'subscription', 'other');
create type public.experiment_arm as enum ('model', 'random', 'explore');
create type public.predicted_band as enum ('low', 'medium', 'high');
create type public.job_status as enum ('queued', 'running', 'succeeded', 'failed', 'dead');
create type public.ledger_entry_type as enum ('earned', 'held', 'released', 'paid', 'reversed', 'fee');

-- DB-only enums
create type public.org_kind as enum ('brand', 'creator', 'internal');
create type public.membership_role as enum ('owner', 'member');

-- updated_at maintenance
create or replace function public.set_updated_at()
returns trigger
language plpgsql
set search_path = ''
as $$
begin
  new.updated_at = now();
  return new;
end;
$$;

-- Append-only guard: metrics, money and decisions are never edited or deleted in place.
-- Changes made by a foreign-key action of a parent row (ON DELETE CASCADE / SET NULL run as
-- nested triggers, so pg_trigger_depth() > 1) are allowed, so deleting an org or a user still works.
-- Tables that must never lose rows (payout_ledger) use ON DELETE RESTRICT foreign keys instead.
create or replace function public.forbid_mutation()
returns trigger
language plpgsql
set search_path = ''
as $$
begin
  if pg_trigger_depth() > 1 then
    return case when tg_op = 'DELETE' then old else new end;
  end if;
  raise exception '% is append-only: insert a new row instead of % (see packages/db/README.md)', tg_table_name, lower(tg_op)
    using errcode = 'P0001';
end;
$$;
