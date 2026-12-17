import "server-only";
import type { Platform } from "@clipping/contracts";
import { getPool } from "../db";
import type { SessionUser } from "../auth";
import type { CreatorTier } from "./config";
import { requireCreator } from "./social-accounts";

export interface CreatorHome {
  profile: { displayName: string | null; niches: string[]; country: string | null; minCpmCents: number | null; tier: CreatorTier; botRisk: number | null; payoutsEnabled: boolean };
  accounts: { id: string; platform: Platform; handle: string | null; followerCount: number | null; connectedAt: Date; vettingTier: CreatorTier | null; vettedAt: Date | null; vettingBy: string | null; vettingPending: boolean; metrics: Record<string, unknown> | null }[];
  assignments: { id: string; status: string; campaignName: string; hookLine: string; format: string; platform: Platform | null; handle: string | null; dueAt: Date | null; submissionStatus: string | null }[];
}

export async function getCreatorHome(user: SessionUser): Promise<CreatorHome> {
  const creatorId = requireCreator(user);
  const pool = getPool();
  const [p, a, w] = await Promise.all([
    pool.query<{ display_name: string | null; niches: string[]; country: string | null; min_cpm_cents: number | null; tier: CreatorTier; bot_risk: number | null; payouts_enabled: boolean }>(
      "select display_name, niches, country, min_cpm_cents, tier, bot_risk, payouts_enabled from public.creators where id = $1",
      [creatorId],
    ),
    pool.query<{ id: string; platform: Platform; handle: string | null; follower_count: number | null; connected_at: Date; tier: CreatorTier | null; vetted_at: Date | null; computed_by: string | null; pending: boolean; metrics: Record<string, unknown> | null }>(
      `select s.id, s.platform, s.handle, s.follower_count, s.connected_at, v.tier, v.created_at as vetted_at, v.computed_by, v.metrics,
              exists (select 1 from public.jobs j where j.type = 'compute.vetting' and j.status in ('queued', 'running')
                       and j.payload->>'social_account_id' = s.id::text) as pending
         from public.social_accounts s
         left join lateral (select tier, created_at, computed_by, metrics from public.account_vetting av
                             where av.social_account_id = s.id order by av.created_at desc limit 1) v on true
        where s.creator_id = $1 and s.revoked_at is null
        order by s.platform, s.handle`,
      [creatorId],
    ),
    pool.query<{ id: string; status: string; campaign_name: string; hook_line: string; format: string; platform: Platform | null; handle: string | null; due_at: Date | null; submission_status: string | null }>(
      `select a.id, a.status, c.name as campaign_name, b.content->>'hook_line' as hook_line, b.content->>'format' as format,
              sa.platform, sa.handle, a.due_at,
              (select s.status::text from public.submissions s where s.assignment_id = a.id and s.status <> 'uploaded' order by s.created_at desc limit 1) as submission_status
         from public.assignments a
         join public.briefs b on b.id = a.brief_id
         join public.campaigns c on c.id = a.campaign_id
         left join public.social_accounts sa on sa.id = a.social_account_id
        where a.creator_id = $1 and a.status not in ('declined', 'cancelled', 'expired')
        order by (a.status = 'posted'), a.due_at nulls last
        limit 100`,
      [creatorId],
    ),
  ]);
  const r = p.rows[0]!;
  return {
    profile: { displayName: r.display_name, niches: r.niches, country: r.country, minCpmCents: r.min_cpm_cents, tier: r.tier, botRisk: r.bot_risk, payoutsEnabled: r.payouts_enabled },
    accounts: a.rows.map((x) => ({ id: x.id, platform: x.platform, handle: x.handle, followerCount: x.follower_count, connectedAt: x.connected_at, vettingTier: x.tier, vettedAt: x.vetted_at, vettingBy: x.computed_by, vettingPending: x.pending, metrics: x.metrics })),
    assignments: w.rows.map((x) => ({ id: x.id, status: x.status, campaignName: x.campaign_name, hookLine: x.hook_line, format: x.format, platform: x.platform, handle: x.handle, dueAt: x.due_at, submissionStatus: x.submission_status })),
  };
}

/** Plain-language status of an assignment, for the creator. */
export function nextStep(status: string, submissionStatus: string | null): string {
  if (status === "accepted") return "Film and upload your cut";
  if (status === "cut_submitted") {
    if (submissionStatus === "changes_requested") return "Changes requested: upload a new cut";
    if (submissionStatus === "rejected") return "Cut rejected: upload a new cut";
    return "Cut in review";
  }
  if (status === "approved") return "Approved: review and approve the post";
  if (status === "posted") return "Posted: tracking results";
  return status;
}
