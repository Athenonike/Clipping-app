import "server-only";
import type { BriefContent, Platform } from "@clipping/contracts";
import { getPool } from "../db";
import { HttpError } from "../errors";
import type { SessionUser } from "../auth";
import { ASSIGNMENT_DUE_HOURS, TIER_RANK, type CreatorTier } from "./config";
import { requireCreator } from "./social-accounts";

const LIVE = "('declined', 'cancelled', 'expired')";

export interface MarketplaceBrief {
  briefId: string;
  campaignId: string;
  campaignName: string;
  brandName: string;
  platforms: Platform[];
  cpmCents: number;
  installBonusCents: number;
  capPerPostCents: number | null;
  currency: string;
  endsAt: Date | null;
  content: BriefContent;
  nicheMatch: boolean;
  belowRate: boolean;
  /** Why the creator can't take it, or null if they can. */
  blockedReason: string | null;
  /** The creator's connected accounts that fit the campaign. */
  accounts: { id: string; platform: Platform; handle: string | null }[];
}

interface CreatorCtx {
  tier: CreatorTier;
  niches: string[];
  minCpmCents: number | null;
  accounts: { id: string; platform: Platform; handle: string | null }[];
}

async function creatorCtx(creatorId: string): Promise<CreatorCtx> {
  const pool = getPool();
  const { rows } = await pool.query<{ tier: CreatorTier; niches: string[]; min_cpm_cents: number | null }>(
    "select tier, niches, min_cpm_cents from public.creators where id = $1",
    [creatorId],
  );
  if (!rows[0]) throw new HttpError(404, "creator not found");
  const { rows: accounts } = await pool.query<{ id: string; platform: Platform; handle: string | null }>(
    "select id, platform, handle from public.social_accounts where creator_id = $1 and revoked_at is null order by platform, handle",
    [creatorId],
  );
  return { tier: rows[0].tier, niches: rows[0].niches, minCpmCents: rows[0].min_cpm_cents, accounts };
}

function audienceOf(target: unknown): { minTier: CreatorTier | null; niches: string[] } {
  const t = (target ?? {}) as { min_tier?: unknown; niches?: unknown };
  const minTier = t.min_tier === "a" || t.min_tier === "b" || t.min_tier === "c" ? t.min_tier : null;
  const niches = Array.isArray(t.niches) ? t.niches.filter((n): n is string => typeof n === "string") : [];
  return { minTier, niches };
}

/** Pure eligibility rule, shared by the list and by accept. */
export function eligibility(
  ctx: Pick<CreatorCtx, "tier" | "accounts">,
  campaign: { platforms: Platform[]; minTier: CreatorTier | null },
  sameFormatTaken: boolean,
): string | null {
  if (ctx.tier === "unvetted") return "Connect an account and wait for vetting to pick up briefs.";
  if (ctx.tier === "rejected") return "Your accounts did not pass vetting.";
  if (campaign.minTier && TIER_RANK[ctx.tier] < TIER_RANK[campaign.minTier]) return `This campaign needs tier ${campaign.minTier.toUpperCase()} or above.`;
  if (!ctx.accounts.some((a) => campaign.platforms.includes(a.platform))) return `Connect a ${campaign.platforms.join(", ")} account to take this brief.`;
  if (sameFormatTaken) return "You already have a brief in this format for this campaign.";
  return null;
}

/** Open briefs on active campaigns that nobody is working on yet, best matches first. */
export async function listMarketplace(user: SessionUser, opts: { onlyMatching?: boolean } = {}): Promise<MarketplaceBrief[]> {
  const creatorId = requireCreator(user);
  const ctx = await creatorCtx(creatorId);
  const { rows } = await getPool().query<{
    brief_id: string; campaign_id: string; campaign_name: string; brand_name: string; platforms: Platform[]; cpm_cents: number;
    install_bonus_cents: number; cap_per_post_cents: number | null; currency: string; ends_at: Date | null;
    content: BriefContent; target_audience: unknown; same_format_taken: boolean;
  }>(
    `select b.id as brief_id, c.id as campaign_id, c.name as campaign_name, br.name as brand_name, c.platforms::text[] as platforms, c.cpm_cents,
            c.install_bonus_cents, c.cap_per_post_cents, c.currency, c.ends_at, b.content, c.target_audience,
            exists (select 1 from public.assignments mine join public.briefs mb on mb.id = mine.brief_id
                     where mine.creator_id = $1 and mine.campaign_id = c.id and mine.status not in ${LIVE}
                       and mb.content->>'format' = b.content->>'format') as same_format_taken
       from public.briefs b
       join public.campaigns c on c.id = b.campaign_id
       join public.brands br on br.id = c.brand_id
      where b.status = 'open' and c.status = 'active' and (c.ends_at is null or c.ends_at > now())
        and not exists (select 1 from public.assignments a where a.brief_id = b.id and a.status not in ${LIVE})
      order by b.created_at desc
      limit 200`,
    [creatorId],
  );
  const out = rows.map((r): MarketplaceBrief => {
    const aud = audienceOf(r.target_audience);
    return {
      briefId: r.brief_id, campaignId: r.campaign_id, campaignName: r.campaign_name, brandName: r.brand_name,
      platforms: r.platforms, cpmCents: r.cpm_cents, installBonusCents: r.install_bonus_cents,
      capPerPostCents: r.cap_per_post_cents, currency: r.currency, endsAt: r.ends_at, content: r.content,
      nicheMatch: aud.niches.length === 0 || aud.niches.some((n) => ctx.niches.includes(n)),
      belowRate: ctx.minCpmCents !== null && r.cpm_cents < ctx.minCpmCents,
      blockedReason: eligibility(ctx, { platforms: r.platforms, minTier: aud.minTier }, r.same_format_taken),
      accounts: ctx.accounts.filter((a) => r.platforms.includes(a.platform)),
    };
  });
  const filtered = opts.onlyMatching ? out.filter((b) => b.nicheMatch) : out;
  // Takeable first, then niche matches, then pay.
  return filtered.sort((a, b) =>
    Number(!!a.blockedReason) - Number(!!b.blockedReason) || Number(b.nicheMatch) - Number(a.nicheMatch) || b.cpmCents - a.cpmCents,
  );
}

/** Take a brief for one of the creator's connected accounts. */
export async function acceptBrief(user: SessionUser, briefId: string, socialAccountId: string): Promise<{ assignmentId: string }> {
  const creatorId = requireCreator(user);
  const ctx = await creatorCtx(creatorId);
  const pool = getPool();
  const client = await pool.connect();
  try {
    await client.query("begin");
    const { rows } = await client.query<{ org_id: string; campaign_id: string; status: string; format: string; platforms: Platform[]; campaign_status: string; target_audience: unknown; ends_at: Date | null }>(
      `select b.org_id, b.campaign_id, b.status, b.content->>'format' as format, c.platforms::text[] as platforms, c.status as campaign_status, c.target_audience, c.ends_at
         from public.briefs b join public.campaigns c on c.id = b.campaign_id
        where b.id = $1 for update of b`,
      [briefId],
    );
    const b = rows[0];
    if (!b || b.status !== "open" || b.campaign_status !== "active" || (b.ends_at && b.ends_at <= new Date())) throw new HttpError(404, "This brief is no longer available.");

    const account = ctx.accounts.find((a) => a.id === socialAccountId);
    if (!account) throw new HttpError(400, "Pick one of your connected accounts.");
    if (!b.platforms.includes(account.platform)) throw new HttpError(400, `This campaign runs on ${b.platforms.join(", ")}, not ${account.platform}.`);

    const { rows: taken } = await client.query<{ n: number }>(
      `select count(*)::int as n from public.assignments a
        where a.brief_id = $1 and a.status not in ${LIVE}`,
      [briefId],
    );
    if (taken[0]!.n > 0) throw new HttpError(409, "Another creator just took this brief.");
    const { rows: same } = await client.query<{ n: number }>(
      `select count(*)::int as n from public.assignments a join public.briefs mb on mb.id = a.brief_id
        where a.creator_id = $1 and a.campaign_id = $2 and a.status not in ${LIVE} and mb.content->>'format' = $3`,
      [creatorId, b.campaign_id, b.format],
    );
    const blocked = eligibility(ctx, { platforms: b.platforms, minTier: audienceOf(b.target_audience).minTier }, same[0]!.n > 0);
    if (blocked) throw new HttpError(403, blocked);

    // A creator who withdrew from this brief before gets the same row back.
    const { rows: ins } = await client.query<{ id: string }>(
      `insert into public.assignments (org_id, campaign_id, brief_id, creator_id, social_account_id, status, accepted_at, due_at)
       values ($1, $2, $3, $4, $5, 'accepted', now(), now() + make_interval(hours => $6))
       on conflict (brief_id, creator_id) do update set
         social_account_id = excluded.social_account_id, status = 'accepted', accepted_at = now(), due_at = excluded.due_at
       returning id`,
      [b.org_id, b.campaign_id, briefId, creatorId, socialAccountId, ASSIGNMENT_DUE_HOURS],
    );
    await client.query("commit");
    return { assignmentId: ins[0]!.id };
  } catch (err) {
    await client.query("rollback");
    if ((err as { code?: string }).code === "23505") throw new HttpError(409, "Another creator just took this brief.");
    throw err;
  } finally {
    client.release();
  }
}

/** Give a brief back before the cut is approved. */
export async function withdrawAssignment(user: SessionUser, assignmentId: string): Promise<void> {
  const creatorId = requireCreator(user);
  const { rowCount } = await getPool().query(
    "update public.assignments set status = 'cancelled' where id = $1 and creator_id = $2 and status in ('offered', 'accepted', 'cut_submitted')",
    [assignmentId, creatorId],
  );
  if (!rowCount) throw new HttpError(409, "This brief can't be withdrawn now.");
}
