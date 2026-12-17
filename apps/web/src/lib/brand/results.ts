import "server-only";
import { getPool } from "../db";
import type { PostResult } from "./results-summary";

export type CurvePoint = { t: string; views: number; horizon: string | null };

export type CampaignResults = {
  posts: PostResult[];
  /** Conversions that reached the campaign but not a specific post or assignment (e.g. a generic promo code). */
  unattributed: { clicks: number; installs: number; trials: number };
  curves: Record<string, CurvePoint[]>;
  funded_cents: number;
  earned_cents: number;
};

/**
 * Everything the results page shows for one campaign of `orgId`. Views come from each post's latest metric
 * snapshot (snapshots are cumulative, workstream 7 appends them); conversions are counted per post, falling
 * back to the assignment when the event has no post; creator earnings come from the payout ledger (workstream 8).
 */
export async function getCampaignResults(orgId: string, campaignId: string): Promise<CampaignResults> {
  const pool = getPool();
  const [posts, unattributed, curves, money] = await Promise.all([
    pool.query<PostResult>(
      `select p.id as post_id, p.platform::text as platform, p.url, p.posted_at::text as posted_at,
              c.id as creator_id, coalesce(c.display_name, 'Creator') as creator_name, sa.handle,
              coalesce(h.hook_type::text, b.content->>'hook_type') as hook_type,
              coalesce(b.content->>'hook_line', h.text) as hook_line,
              coalesce(ms.views, 0)::float8 as views,
              coalesce(cv.clicks, 0)::int as clicks, coalesce(cv.installs, 0)::int as installs, coalesce(cv.trials, 0)::int as trials,
              coalesce(pl.earned, 0)::float8 as earned_cents
         from public.posts p
         join public.assignments a on a.id = p.assignment_id and a.org_id = p.org_id
         join public.briefs b on b.id = a.brief_id and b.org_id = a.org_id
         join public.variants v on v.id = b.variant_id and v.org_id = b.org_id
         left join public.hooks h on h.id = v.hook_id and h.org_id = v.org_id
         join public.creators c on c.id = p.creator_id
         left join public.social_accounts sa on sa.id = p.social_account_id
         left join lateral (select m.views from public.metric_snapshots m where m.post_id = p.id
                             order by m.captured_at desc limit 1) ms on true
         left join lateral (
           select count(*) filter (where e.event_type = 'click') as clicks,
                  count(*) filter (where e.event_type = 'install') as installs,
                  count(*) filter (where e.event_type = 'trial') as trials
             from public.conversion_events e
            where e.campaign_id = a.campaign_id
              and (e.post_id = p.id or (e.post_id is null and e.assignment_id = p.assignment_id))) cv on true
         left join lateral (select sum(l.amount_cents) as earned from public.payout_ledger l
                             where l.post_id = p.id and l.entry_type in ('earned', 'reversed')) pl on true
        where p.org_id = $1 and a.campaign_id = $2
        order by coalesce(cv.installs, 0) desc, coalesce(ms.views, 0) desc`,
      [orgId, campaignId],
    ),
    pool.query<{ clicks: number; installs: number; trials: number }>(
      `select count(*) filter (where event_type = 'click')::int as clicks,
              count(*) filter (where event_type = 'install')::int as installs,
              count(*) filter (where event_type = 'trial')::int as trials
         from public.conversion_events where org_id = $1 and campaign_id = $2 and post_id is null and assignment_id is null`,
      [orgId, campaignId],
    ),
    pool.query<{ post_id: string; t: string; views: number; horizon: string | null }>(
      `select m.post_id, m.captured_at::text as t, m.views::float8 as views, m.horizon::text as horizon
         from public.metric_snapshots m
         join public.posts p on p.id = m.post_id and p.org_id = m.org_id
         join public.assignments a on a.id = p.assignment_id and a.org_id = p.org_id
        where m.org_id = $1 and a.campaign_id = $2 and m.views is not null
        order by m.post_id, m.captured_at`,
      [orgId, campaignId],
    ),
    pool.query<{ funded: number; earned: number }>(
      `select coalesce((select sum(amount_cents) from public.invoices where org_id = $1 and campaign_id = $2 and status = 'paid'), 0)::float8 as funded,
              coalesce((select sum(amount_cents) from public.payout_ledger where org_id = $1 and campaign_id = $2
                          and entry_type in ('earned', 'reversed')), 0)::float8 as earned`,
      [orgId, campaignId],
    ),
  ]);
  const byPost: Record<string, CurvePoint[]> = {};
  for (const r of curves.rows) (byPost[r.post_id] ??= []).push({ t: r.t, views: r.views, horizon: r.horizon });
  return {
    posts: posts.rows,
    unattributed: unattributed.rows[0] ?? { clicks: 0, installs: 0, trials: 0 },
    curves: byPost,
    funded_cents: money.rows[0]?.funded ?? 0,
    earned_cents: money.rows[0]?.earned ?? 0,
  };
}
