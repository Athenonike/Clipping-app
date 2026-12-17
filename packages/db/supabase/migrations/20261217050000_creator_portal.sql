-- Creator portal (workstream 5): creator rates, the creator's per-post approval, one live
-- assignment per brief, and one SQL function that turns account vetting into the creator's tier.
-- Additive only: no existing column, policy or function changes.

-- Onboarding asks for a minimum rate; the marketplace shows campaigns below it as "below your rate".
alter table public.creators
  add column min_cpm_cents integer check (min_cpm_cents is null or min_cpm_cents >= 0);
grant update (min_cpm_cents) on public.creators to authenticated;

-- The creator's explicit approval of this exact cut, caption and disclosure for this account
-- (the "tap Post" in the build plan's publishing path). Nothing is posted, by hand or by API,
-- without it. What they approved is recorded in audit_log (action 'post.creator_approved').
alter table public.posts add column creator_approved_at timestamptz;

-- Every published video must be distinct, so a brief is worked by one creator at a time.
-- Re-issuing a winning brief to more creators creates a new brief (with a new variant).
create unique index assignments_one_live_per_brief on public.assignments (brief_id)
  where status not in ('declined', 'cancelled', 'expired');

-- A creator's tier is the best tier among their connected accounts' latest vetting (job or admin
-- override), and their bot risk the highest. No vetted account means 'unvetted'.
create or replace function public.refresh_creator_tier(p_creator_id uuid)
returns public.creator_tier
language plpgsql
security definer
set search_path = ''
as $$
declare
  v_tier public.creator_tier;
  v_risk real;
begin
  with latest as (
    select distinct on (v.social_account_id) v.tier, v.bot_risk
      from public.account_vetting v
      join public.social_accounts s on s.id = v.social_account_id
     where s.creator_id = p_creator_id and s.revoked_at is null
     order by v.social_account_id, v.created_at desc
  )
  select case
           when count(*) = 0 then 'unvetted'
           when bool_or(tier = 'a') then 'a'
           when bool_or(tier = 'b') then 'b'
           when bool_or(tier = 'c') then 'c'
           when bool_or(tier = 'rejected') then 'rejected'
           else 'unvetted'
         end::public.creator_tier,
         max(bot_risk)
    into v_tier, v_risk
    from latest;

  update public.creators
     set tier = v_tier,
         bot_risk = v_risk,
         vetted_at = case when v_tier = 'unvetted' then null else now() end
   where id = p_creator_id;
  return v_tier;
end;
$$;

revoke all on function public.refresh_creator_tier(uuid) from public, anon, authenticated;
grant execute on function public.refresh_creator_tier(uuid) to service_role;
