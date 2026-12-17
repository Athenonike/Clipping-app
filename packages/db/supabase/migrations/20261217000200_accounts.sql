-- Accounts: orgs, profiles, memberships, plus RLS helper functions and the signup trigger.

create table public.orgs (
  id uuid primary key default gen_random_uuid(),
  kind public.org_kind not null,
  name text not null check (length(name) between 1 and 200),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

-- One row per auth user. platform_role decides which dashboard they get.
create table public.profiles (
  id uuid primary key references auth.users (id) on delete cascade,
  platform_role public.platform_role not null,
  display_name text,
  email text,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create table public.memberships (
  org_id uuid not null references public.orgs (id) on delete cascade,
  user_id uuid not null references auth.users (id) on delete cascade,
  role public.membership_role not null default 'member',
  created_at timestamptz not null default now(),
  primary key (org_id, user_id)
);
create index memberships_user_idx on public.memberships (user_id);

create trigger orgs_updated_at before update on public.orgs for each row execute function public.set_updated_at();
create trigger profiles_updated_at before update on public.profiles for each row execute function public.set_updated_at();

-- RLS helpers. SECURITY DEFINER so policies can call them without recursive RLS checks.
create or replace function public.is_admin()
returns boolean
language sql
stable
security definer
set search_path = ''
as $$
  select exists (
    select 1 from public.profiles p where p.id = auth.uid() and p.platform_role = 'admin'
  );
$$;

create or replace function public.is_org_member(p_org_id uuid)
returns boolean
language sql
stable
security definer
set search_path = ''
as $$
  select exists (
    select 1 from public.memberships m where m.org_id = p_org_id and m.user_id = auth.uid()
  );
$$;

-- Prevent users from promoting themselves to admin.
create or replace function public.guard_profile_role()
returns trigger
language plpgsql
set search_path = ''
as $$
begin
  if new.platform_role is distinct from old.platform_role
     and coalesce(auth.role(), '') <> 'service_role'
     and not public.is_admin() then
    raise exception 'only an admin can change platform_role';
  end if;
  return new;
end;
$$;
create trigger profiles_guard_role before update on public.profiles for each row execute function public.guard_profile_role();
