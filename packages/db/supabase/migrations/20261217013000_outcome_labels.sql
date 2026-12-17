-- Virality brief V3: one row per labeled post, joined to the brief, variant and prediction that produced it.
-- This is what the experiment report (V5) and the trained ranker (V6) read. post_outcomes is append-only, so the
-- view takes the newest label per (post, label_version).
-- security_invoker: callers see only rows the underlying tables' RLS lets them read.

create view public.post_outcome_labels
with (security_invoker = true)
as
select distinct on (o.post_id, o.label_version)
  o.id as outcome_id,
  o.org_id,
  o.post_id,
  p.platform,
  p.posted_at,
  p.creator_id,
  p.social_account_id,
  a.campaign_id,
  a.id as assignment_id,
  b.id as brief_id,
  v.id as variant_id,
  v.hook_id,
  v.moment_id,
  v.format,
  coalesce(a.experiment_arm, b.experiment_arm, v.selection_arm) as experiment_arm,
  v.selection_rank,
  pr.model_version as predicted_by,
  pr.predicted_lift,
  pr.uncertainty as predicted_uncertainty,
  o.baseline_id,
  o.horizon,
  o.views,
  o.lift_views,
  o.lift_shares,
  o.lift_installs,
  o.is_hit,
  o.label_version,
  o.computed_at
from public.post_outcomes o
join public.posts p on p.id = o.post_id and p.org_id = o.org_id
join public.assignments a on a.id = p.assignment_id and a.org_id = p.org_id
join public.briefs b on b.id = a.brief_id and b.org_id = a.org_id
join public.variants v on v.id = b.variant_id and v.org_id = b.org_id
left join public.predictions pr on pr.id = b.prediction_id and pr.org_id = b.org_id
order by o.post_id, o.label_version, o.computed_at desc;

revoke all on public.post_outcome_labels from anon;
grant select on public.post_outcome_labels to authenticated;

-- The outcome sweep looks for published posts that still need a snapshot or a label.
create index posts_published_idx on public.posts (posted_at) where publish_status = 'published';
-- ...and skips keys whose last job failed recently, so a broken post is not retried on every sweep.
create index jobs_dedupe_key_idx on public.jobs (dedupe_key, updated_at desc) where dedupe_key is not null;
