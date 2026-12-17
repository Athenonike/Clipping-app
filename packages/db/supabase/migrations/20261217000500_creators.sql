-- Creators: creator profiles, connected social accounts, vetting, baselines. Plus the signup trigger.

create type public.creator_tier as enum ('unvetted', 'a', 'b', 'c', 'rejected');

create table public.creators (
  id uuid primary key default gen_random_uuid(),
  -- Each creator has a personal org (kind = 'creator') so creator-owned rows carry an org_id like everything else.
  org_id uuid not null references public.orgs (id) on delete cascade,
  user_id uuid not null unique references auth.users (id) on delete cascade,
  display_name text,
  niches text[] not null default '{}',
  country text,
  tier public.creator_tier not null default 'unvetted',
  bot_risk real check (bot_risk is null or bot_risk between 0 and 1),
  vetted_at timestamptz,
  stripe_account_id text unique,
  payouts_enabled boolean not null default false,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  unique (id, org_id)
);

create or replace function public.current_creator_id()
returns uuid
language sql
stable
security definer
set search_path = ''
as $$
  select c.id from public.creators c where c.user_id = auth.uid();
$$;

-- OAuth tokens are encrypted by the application (AES-256-GCM, key TOKEN_ENCRYPTION_KEY) before insert,
-- and the token columns are not readable by end users at all (see column grants in the RLS migration).
create table public.social_accounts (
  id uuid primary key default gen_random_uuid(),
  org_id uuid not null,
  creator_id uuid not null,
  platform public.platform not null,
  platform_account_id text not null,
  handle text,
  is_professional boolean,
  access_token_enc bytea,
  refresh_token_enc bytea,
  token_expires_at timestamptz,
  scopes text[] not null default '{}',
  follower_count integer,
  connected_at timestamptz not null default now(),
  revoked_at timestamptz,
  last_synced_at timestamptz,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  unique (id, org_id),
  unique (platform, platform_account_id),
  foreign key (creator_id, org_id) references public.creators (id, org_id) on delete cascade
);
create index social_accounts_creator_idx on public.social_accounts (creator_id);

create table public.account_vetting (
  id uuid primary key default gen_random_uuid(),
  org_id uuid not null,
  social_account_id uuid not null,
  metrics jsonb not null default '{}'::jsonb,
  tier public.creator_tier not null,
  bot_risk real check (bot_risk is null or bot_risk between 0 and 1),
  computed_by text not null check (computed_by in ('job', 'admin')),
  override_reason text,
  decided_by uuid references auth.users (id) on delete set null,
  created_at timestamptz not null default now(),
  foreign key (social_account_id, org_id) references public.social_accounts (id, org_id) on delete cascade,
  check (computed_by = 'job' or override_reason is not null)
);
create index account_vetting_account_idx on public.account_vetting (social_account_id, created_at desc);

-- Creator baseline for lift labels: median of the last N posts, recomputed daily (virality brief V3).
create table public.creator_baselines (
  id uuid primary key default gen_random_uuid(),
  org_id uuid not null,
  social_account_id uuid not null,
  computed_at timestamptz not null default now(),
  window_posts integer not null default 20,
  median_views_72h double precision,
  median_shares_per_view double precision,
  median_installs_per_1k double precision,
  details jsonb not null default '{}'::jsonb,
  unique (id, org_id),
  foreign key (social_account_id, org_id) references public.social_accounts (id, org_id) on delete cascade
);
create index creator_baselines_account_idx on public.creator_baselines (social_account_id, computed_at desc);

create trigger creators_updated_at before update on public.creators for each row execute function public.set_updated_at();
create trigger social_accounts_updated_at before update on public.social_accounts for each row execute function public.set_updated_at();
create trigger account_vetting_append_only before update or delete on public.account_vetting for each row execute function public.forbid_mutation();
create trigger creator_baselines_append_only before update or delete on public.creator_baselines for each row execute function public.forbid_mutation();

-- Signup: every new auth user gets a profile, an org and a membership. The role comes from
-- signUp({ options: { data: { role: 'brand' | 'creator', org_name?, display_name? } } }).
-- 'admin' (or anything unknown) is never honoured from signup metadata; it falls back to 'creator',
-- the role with the narrowest data access. Admins are promoted by an existing admin or via SQL.
create or replace function public.handle_new_user()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
declare
  v_meta jsonb := coalesce(new.raw_user_meta_data, '{}'::jsonb);
  v_role public.platform_role := case v_meta ->> 'role' when 'brand' then 'brand'::public.platform_role else 'creator'::public.platform_role end;
  v_display text := nullif(trim(coalesce(v_meta ->> 'display_name', '')), '');
  v_org_name text;
  v_org_id uuid;
begin
  v_display := coalesce(v_display, split_part(coalesce(new.email, ''), '@', 1), 'New user');
  v_org_name := case
    when v_role = 'brand' then coalesce(nullif(trim(coalesce(v_meta ->> 'org_name', '')), ''), v_display)
    else v_display
  end;

  insert into public.profiles (id, platform_role, display_name, email)
  values (new.id, v_role, v_display, new.email);

  insert into public.orgs (kind, name)
  values (case when v_role = 'brand' then 'brand'::public.org_kind else 'creator'::public.org_kind end, v_org_name)
  returning id into v_org_id;

  insert into public.memberships (org_id, user_id, role) values (v_org_id, new.id, 'owner');

  if v_role = 'creator' then
    insert into public.creators (org_id, user_id, display_name) values (v_org_id, new.id, v_display);
  end if;

  return new;
end;
$$;

create trigger on_auth_user_created
  after insert on auth.users
  for each row execute function public.handle_new_user();
