-- Row-level security for every table.
--
-- Model:
--   * Reads: members of a row's org can read it; admins can read everything; creators get narrow,
--     explicit cross-org reads (open briefs, their own assignments, posts, earnings).
--   * Writes: almost all writes go through trusted server code (Next.js route handlers / server
--     actions with the service-role client, and services/media), which bypasses RLS after doing
--     its own checks. Only a few user-facing edits are allowed directly, listed at the bottom.
--   * anon (not signed in) can read nothing.

-- 1. Enable RLS everywhere in public.
do $$
declare t text;
begin
  for t in select tablename from pg_tables where schemaname = 'public' loop
    execute format('alter table public.%I enable row level security', t);
  end loop;
end $$;

revoke all on all tables in schema public from anon;
revoke all on all sequences in schema public from anon;
alter default privileges in schema public revoke all on tables from anon;

-- 2. Standard policies for tables with an org_id: org members read, admins read.
do $$
declare t text;
begin
  foreach t in array array[
    'brands', 'campaigns', 'source_videos', 'transcripts', 'moments', 'generation_batches', 'hooks',
    'variants', 'predictions', 'briefs', 'creators', 'social_accounts', 'account_vetting',
    'creator_baselines', 'assignments', 'submissions', 'posts', 'metric_snapshots', 'tracking_links',
    'link_clicks', 'promo_codes', 'conversion_events', 'post_outcomes', 'payout_ledger', 'invoices',
    'review_decisions', 'dup_checks', 'fraud_flags', 'jobs', 'video_features', 'embeddings',
    'experiments', 'audit_log'
  ] loop
    execute format(
      'create policy %I on public.%I for select to authenticated using (org_id is not null and public.is_org_member(org_id))',
      t || '_member_read', t);
    execute format(
      'create policy %I on public.%I for select to authenticated using (public.is_admin())',
      t || '_admin_read', t);
  end loop;
end $$;

-- 3. Platform-wide tables: admins only.
do $$
declare t text;
begin
  foreach t in array array['public_videos', 'patterns', 'model_versions', 'bandit_arms'] loop
    execute format('create policy %I on public.%I for select to authenticated using (public.is_admin())', t || '_admin_read', t);
  end loop;
end $$;

-- 4. Accounts.
create policy orgs_member_read on public.orgs for select to authenticated
  using (public.is_org_member(id) or public.is_admin());

create policy memberships_read on public.memberships for select to authenticated
  using (user_id = auth.uid() or public.is_org_member(org_id) or public.is_admin());

create policy profiles_self_read on public.profiles for select to authenticated
  using (id = auth.uid() or public.is_admin());

-- 5. Creator-facing cross-org reads.
create policy campaigns_creator_read_active on public.campaigns for select to authenticated
  using (status = 'active' and public.current_creator_id() is not null);

create policy brands_creator_read_active on public.brands for select to authenticated
  using (
    public.current_creator_id() is not null
    and exists (select 1 from public.campaigns c where c.brand_id = brands.id and c.status = 'active')
  );

create policy briefs_creator_read on public.briefs for select to authenticated
  using (
    (status = 'open' and public.current_creator_id() is not null)
    or exists (select 1 from public.assignments a where a.brief_id = briefs.id and a.creator_id = public.current_creator_id())
  );

create policy assignments_creator_read on public.assignments for select to authenticated
  using (creator_id = public.current_creator_id());

create policy submissions_creator_read on public.submissions for select to authenticated
  using (creator_id = public.current_creator_id());

create policy posts_creator_read on public.posts for select to authenticated
  using (creator_id = public.current_creator_id());

create policy payout_ledger_creator_read on public.payout_ledger for select to authenticated
  using (creator_id is not null and creator_id = public.current_creator_id());

create policy metric_snapshots_creator_read on public.metric_snapshots for select to authenticated
  using (exists (select 1 from public.posts p where p.id = metric_snapshots.post_id and p.creator_id = public.current_creator_id()));

create policy post_outcomes_creator_read on public.post_outcomes for select to authenticated
  using (exists (select 1 from public.posts p where p.id = post_outcomes.post_id and p.creator_id = public.current_creator_id()));

create policy tracking_links_creator_read on public.tracking_links for select to authenticated
  using (exists (select 1 from public.assignments a where a.id = tracking_links.assignment_id and a.creator_id = public.current_creator_id()));

create policy promo_codes_creator_read on public.promo_codes for select to authenticated
  using (exists (select 1 from public.assignments a where a.id = promo_codes.assignment_id and a.creator_id = public.current_creator_id()));

-- Brands see the creators (and their handles) working on their campaigns.
create policy creators_brand_read on public.creators for select to authenticated
  using (exists (select 1 from public.assignments a where a.creator_id = creators.id and public.is_org_member(a.org_id)));

create policy social_accounts_brand_read on public.social_accounts for select to authenticated
  using (exists (select 1 from public.assignments a where a.social_account_id = social_accounts.id and public.is_org_member(a.org_id)));

-- OAuth token columns are never readable or writable by end users, whatever the row policy says.
revoke select, insert, update on public.social_accounts from authenticated;
grant select (id, org_id, creator_id, platform, platform_account_id, handle, is_professional, token_expires_at,
              scopes, follower_count, connected_at, revoked_at, last_synced_at, created_at, updated_at)
  on public.social_accounts to authenticated;

-- 6. Direct user writes (everything else goes through the server).
create policy profiles_self_update on public.profiles for update to authenticated
  using (id = auth.uid()) with check (id = auth.uid());
revoke update on public.profiles from authenticated;
grant update (display_name) on public.profiles to authenticated;

create policy creators_self_update on public.creators for update to authenticated
  using (user_id = auth.uid()) with check (user_id = auth.uid());
revoke update on public.creators from authenticated;
grant update (display_name, niches, country) on public.creators to authenticated;

create policy brands_member_insert on public.brands for insert to authenticated
  with check (
    public.is_org_member(org_id)
    and exists (select 1 from public.orgs o where o.id = org_id and o.kind = 'brand')
  );
create policy brands_member_update on public.brands for update to authenticated
  using (public.is_org_member(org_id)) with check (public.is_org_member(org_id));

-- Brands edit campaigns only while they are drafts; funding and activation are server-side.
create policy campaigns_member_insert on public.campaigns for insert to authenticated
  with check (public.is_org_member(org_id) and status = 'draft');
create policy campaigns_member_update_draft on public.campaigns for update to authenticated
  using (public.is_org_member(org_id) and status = 'draft')
  with check (public.is_org_member(org_id) and status = 'draft');
