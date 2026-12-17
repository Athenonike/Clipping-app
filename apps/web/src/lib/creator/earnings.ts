import "server-only";
import type { Platform } from "@clipping/contracts";
import { getPool } from "../db";
import type { SessionUser } from "../auth";
import { requireCreator } from "./social-accounts";

export interface EarningsSummary {
  currency: string;
  earnedCents: number;
  heldCents: number;
  releasedCents: number;
  paidCents: number;
  reversedCents: number;
}

export interface PostEarnings {
  postId: string;
  campaignName: string;
  platform: Platform;
  url: string | null;
  postedAt: Date | null;
  views: number | null;
  installs: number;
  /** CPM on latest views plus install bonus, capped per post. Before fraud checks and verification. */
  estimateCents: number;
  /** What the ledger actually credits for this post so far. */
  ledgerCents: number;
}

export interface LedgerRow {
  id: string;
  createdAt: Date;
  entryType: string;
  amountCents: number;
  currency: string;
  campaignName: string;
  memo: string | null;
}

/** Pure: CPM on views plus install bonus, capped per post. Workstream 8 owns the real calculator. */
export function estimatePostCents(views: number | null, installs: number, cpmCents: number, installBonusCents: number, capCents: number | null): number {
  const raw = Math.floor(((views ?? 0) * cpmCents) / 1000) + installs * installBonusCents;
  return capCents === null ? raw : Math.min(raw, capCents);
}

export async function getEarnings(user: SessionUser): Promise<{ totals: EarningsSummary[]; posts: PostEarnings[]; ledger: LedgerRow[] }> {
  const creatorId = requireCreator(user);
  const pool = getPool();
  const [totals, posts, ledger] = await Promise.all([
    pool.query<{ currency: string; earned_cents: string | null; held_cents: string | null; released_cents: string | null; paid_cents: string | null; reversed_cents: string | null }>(
      "select currency, earned_cents, held_cents, released_cents, paid_cents, reversed_cents from public.creator_balances where creator_id = $1 order by currency",
      [creatorId],
    ),
    pool.query<{ id: string; campaign_name: string; platform: Platform; url: string | null; posted_at: Date | null; views: string | null; installs: number; cpm_cents: number; install_bonus_cents: number; cap_per_post_cents: number | null; ledger_cents: string }>(
      `select p.id, c.name as campaign_name, p.platform, p.url, p.posted_at,
              (select m.views from public.metric_snapshots m where m.post_id = p.id and m.views is not null order by m.captured_at desc limit 1) as views,
              (select count(*)::int from public.conversion_events e where e.post_id = p.id and e.event_type = 'install') as installs,
              c.cpm_cents, c.install_bonus_cents, c.cap_per_post_cents,
              coalesce((select sum(l.amount_cents) from public.payout_ledger l where l.post_id = p.id and l.creator_id = p.creator_id and l.entry_type in ('earned', 'reversed')), 0) as ledger_cents
         from public.posts p
         join public.assignments a on a.id = p.assignment_id
         join public.campaigns c on c.id = a.campaign_id
        where p.creator_id = $1 and p.url is not null
        order by p.posted_at desc nulls last
        limit 100`,
      [creatorId],
    ),
    pool.query<{ id: string; created_at: Date; entry_type: string; amount_cents: string; currency: string; campaign_name: string; memo: string | null }>(
      `select l.id::text, l.created_at, l.entry_type, l.amount_cents, l.currency, c.name as campaign_name, l.memo
         from public.payout_ledger l join public.campaigns c on c.id = l.campaign_id
        where l.creator_id = $1 order by l.created_at desc, l.id desc limit 100`,
      [creatorId],
    ),
  ]);
  const n = (v: string | null) => Number(v ?? 0);
  return {
    totals: totals.rows.map((t) => ({ currency: t.currency, earnedCents: n(t.earned_cents), heldCents: n(t.held_cents), releasedCents: n(t.released_cents), paidCents: n(t.paid_cents), reversedCents: n(t.reversed_cents) })),
    posts: posts.rows.map((p) => ({
      postId: p.id, campaignName: p.campaign_name, platform: p.platform, url: p.url, postedAt: p.posted_at,
      views: p.views === null ? null : Number(p.views), installs: p.installs,
      estimateCents: estimatePostCents(p.views === null ? null : Number(p.views), p.installs, p.cpm_cents, p.install_bonus_cents, p.cap_per_post_cents),
      ledgerCents: Number(p.ledger_cents),
    })),
    ledger: ledger.rows.map((l) => ({ id: l.id, createdAt: l.created_at, entryType: l.entry_type, amountCents: Number(l.amount_cents), currency: l.currency, campaignName: l.campaign_name, memo: l.memo })),
  };
}

export function money(cents: number, currency = "USD"): string {
  return new Intl.NumberFormat("en-US", { style: "currency", currency }).format(cents / 100);
}
