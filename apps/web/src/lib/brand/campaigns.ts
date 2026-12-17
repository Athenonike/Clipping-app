import "server-only";
import type { Queryable } from "@clipping/db";
import type { PoolClient } from "pg";
import { enqueueJob, getPool } from "../db";
import type { SessionUser } from "../auth";
import { HttpError } from "../errors";
import type { BrandProfileInput, CampaignInput } from "./campaign-form";

// Brand-side reads and writes. Every query is scoped to the caller's brand org explicitly (the pool bypasses
// RLS), and every write goes through here after that check, per packages/db/README.md rule 2.

export type CampaignStatus = "draft" | "funded" | "active" | "paused" | "completed" | "cancelled";

export type BrandContext = {
  orgId: string;
  orgName: string;
  brand: BrandRow | null;
};

export type BrandRow = {
  id: string;
  name: string;
  website_url: string | null;
  app_category: string | null;
  ios_app_id: string | null;
  android_package: string | null;
};

export type CampaignRow = {
  id: string;
  org_id: string;
  brand_id: string;
  name: string;
  status: CampaignStatus;
  currency: string;
  budget_cents: string;
  cpm_cents: number;
  install_bonus_cents: number;
  trial_bonus_cents: number;
  cap_per_post_cents: number | null;
  platforms: string[];
  target_audience: Record<string, unknown>;
  destination_url: string | null;
  mmp: string;
  starts_at: Date | null;
  ends_at: Date | null;
  created_at: Date;
};

export type Db = Queryable;

/** The caller's brand org and its brand profile (null until onboarding). Admins need a brand org too. */
export async function getBrandContext(user: SessionUser): Promise<BrandContext | null> {
  const { rows } = await getPool().query<{ org_id: string; org_name: string; brand: BrandRow | null }>(
    `select o.id as org_id, o.name as org_name,
            (select to_jsonb(b) - 'org_id' - 'created_at' - 'updated_at' from public.brands b
              where b.org_id = o.id order by b.created_at limit 1) as brand
       from public.orgs o
      where o.id = any($1::uuid[]) and o.kind = 'brand'
      order by o.created_at limit 1`,
    [user.orgIds],
  );
  const r = rows[0];
  return r ? { orgId: r.org_id, orgName: r.org_name, brand: r.brand } : null;
}

export async function requireBrandContext(user: SessionUser): Promise<BrandContext & { brand: BrandRow }> {
  const ctx = await getBrandContext(user);
  if (!ctx) throw new HttpError(403, "this account has no brand org");
  if (!ctx.brand) throw new HttpError(409, "finish the brand profile first");
  return ctx as BrandContext & { brand: BrandRow };
}

export async function audit(db: Db, user: SessionUser, orgId: string, action: string, subjectType: string, subjectId: string, data: object = {}) {
  await db.query(
    "insert into public.audit_log (org_id, actor_id, action, subject_type, subject_id, data) values ($1, $2, $3, $4, $5, $6)",
    [orgId, user.id, action, subjectType, subjectId, JSON.stringify(data)],
  );
}

export async function withTx<T>(fn: (db: PoolClient) => Promise<T>): Promise<T> {
  const client = await getPool().connect();
  try {
    await client.query("begin");
    const out = await fn(client);
    await client.query("commit");
    return out;
  } catch (err) {
    await client.query("rollback");
    throw err;
  } finally {
    client.release();
  }
}

/** Create or update the org's brand profile (onboarding step). */
export async function saveBrandProfile(user: SessionUser, input: BrandProfileInput): Promise<BrandRow> {
  const ctx = await getBrandContext(user);
  if (!ctx) throw new HttpError(403, "this account has no brand org");
  return withTx(async (db) => {
    const vals = [input.name, input.website_url, input.app_category, input.ios_app_id, input.android_package];
    const { rows } = ctx.brand
      ? await db.query<BrandRow>(
          `update public.brands set name = $1, website_url = $2, app_category = $3, ios_app_id = $4, android_package = $5
            where id = $6 and org_id = $7
            returning id, name, website_url, app_category, ios_app_id, android_package`,
          [...vals, ctx.brand.id, ctx.orgId],
        )
      : await db.query<BrandRow>(
          `insert into public.brands (org_id, name, website_url, app_category, ios_app_id, android_package)
           values ($6, $1, $2, $3, $4, $5)
           returning id, name, website_url, app_category, ios_app_id, android_package`,
          [...vals, ctx.orgId],
        );
    await audit(db, user, ctx.orgId, ctx.brand ? "brand.updated" : "brand.created", "brand", rows[0]!.id, input);
    return rows[0]!;
  });
}

const CAMPAIGN_COLS = `id, org_id, brand_id, name, status, currency, budget_cents, cpm_cents, install_bonus_cents,
  trial_bonus_cents, cap_per_post_cents, platforms::text[] as platforms, target_audience, destination_url, mmp,
  starts_at, ends_at, created_at`;

export async function listCampaigns(orgId: string) {
  const { rows } = await getPool().query<CampaignRow & { funded_cents: string; brief_counts: Record<string, number> }>(
    `select ${CAMPAIGN_COLS},
            coalesce((select sum(i.amount_cents) from public.invoices i where i.campaign_id = c.id and i.status = 'paid'), 0) as funded_cents,
            coalesce((select jsonb_object_agg(s.status, s.n) from (
                select b.status, count(*)::int as n from public.briefs b where b.campaign_id = c.id group by b.status) s), '{}') as brief_counts
       from public.campaigns c where c.org_id = $1 order by c.created_at desc`,
    [orgId],
  );
  return rows;
}

/** One campaign of the caller's org, or 404 (also for another org's campaign). */
export async function getCampaign(orgId: string, campaignId: string, db: Db = getPool()): Promise<CampaignRow> {
  if (!/^[0-9a-f-]{36}$/i.test(campaignId)) throw new HttpError(404, "campaign not found");
  const { rows } = await db.query<CampaignRow>(`select ${CAMPAIGN_COLS} from public.campaigns c where id = $1 and org_id = $2`, [campaignId, orgId]);
  if (!rows[0]) throw new HttpError(404, "campaign not found");
  return rows[0];
}

function campaignValues(input: CampaignInput) {
  return [
    input.name, input.budget_cents, input.cpm_cents, input.install_bonus_cents, input.trial_bonus_cents, input.cap_per_post_cents,
    input.platforms, JSON.stringify(input.target_audience), input.destination_url, input.mmp, input.starts_at, input.ends_at,
  ];
}

export async function createCampaign(user: SessionUser, input: CampaignInput): Promise<string> {
  const ctx = await requireBrandContext(user);
  return withTx(async (db) => {
    const { rows } = await db.query<{ id: string }>(
      `insert into public.campaigns (name, budget_cents, cpm_cents, install_bonus_cents, trial_bonus_cents, cap_per_post_cents,
          platforms, target_audience, destination_url, mmp, starts_at, ends_at, org_id, brand_id, created_by, status)
       values ($1, $2, $3, $4, $5, $6, $7::public.platform[], $8, $9, $10, $11, $12, $13, $14, $15, 'draft') returning id`,
      [...campaignValues(input), ctx.orgId, ctx.brand.id, user.id],
    );
    await audit(db, user, ctx.orgId, "campaign.created", "campaign", rows[0]!.id, input);
    return rows[0]!.id;
  });
}

/** Campaign terms are editable only while the campaign is a draft: funding locks them. */
export async function updateCampaign(user: SessionUser, campaignId: string, input: CampaignInput): Promise<void> {
  const ctx = await requireBrandContext(user);
  await withTx(async (db) => {
    const c = await getCampaign(ctx.orgId, campaignId, db);
    if (c.status !== "draft") throw new HttpError(409, `a ${c.status} campaign cannot be edited`);
    const open = await db.query("select 1 from public.invoices where campaign_id = $1 and status = 'open' limit 1", [campaignId]);
    if (open.rowCount) throw new HttpError(409, "a payment for this campaign is in progress");
    await db.query(
      `update public.campaigns set name = $1, budget_cents = $2, cpm_cents = $3, install_bonus_cents = $4, trial_bonus_cents = $5,
          cap_per_post_cents = $6, platforms = $7::public.platform[], target_audience = $8, destination_url = $9, mmp = $10,
          starts_at = $11, ends_at = $12
        where id = $13 and org_id = $14 and status = 'draft'`,
      [...campaignValues(input), campaignId, ctx.orgId],
    );
    await audit(db, user, ctx.orgId, "campaign.updated", "campaign", campaignId, input);
  });
}

/**
 * Status changes a brand can make. Funding (draft → funded) only happens through payments.ts.
 * Briefs follow the campaign: "open" means visible to creators, so launching or resuming opens every
 * approved brief, and pausing puts open briefs back to approved.
 */
export const TRANSITIONS = {
  launch: { from: ["funded"], to: "active", briefs: ["approved", "open"] },
  pause: { from: ["active"], to: "paused", briefs: ["open", "approved"] },
  resume: { from: ["paused"], to: "active", briefs: ["approved", "open"] },
  cancel: { from: ["draft"], to: "cancelled", briefs: null },
} as const satisfies Record<string, { from: CampaignStatus[]; to: CampaignStatus; briefs: readonly [string, string] | null }>;
export type CampaignAction = keyof typeof TRANSITIONS;

export async function changeCampaignStatus(user: SessionUser, campaignId: string, action: CampaignAction): Promise<CampaignStatus> {
  const t = TRANSITIONS[action];
  if (!t) throw new HttpError(400, "unknown action");
  const ctx = await requireBrandContext(user);
  return withTx(async (db) => {
    const c = await getCampaign(ctx.orgId, campaignId, db);
    if (!(t.from as readonly string[]).includes(c.status)) throw new HttpError(409, `cannot ${action} a ${c.status} campaign`);
    await db.query("update public.campaigns set status = $1 where id = $2 and org_id = $3", [t.to, campaignId, ctx.orgId]);
    let briefsMoved = 0;
    if (t.briefs) {
      const r = await db.query("update public.briefs set status = $1 where campaign_id = $2 and org_id = $3 and status = $4", [t.briefs[1], campaignId, ctx.orgId, t.briefs[0]]);
      briefsMoved = r.rowCount ?? 0;
    }
    await audit(db, user, ctx.orgId, `campaign.${action}`, "campaign", campaignId, { from: c.status, to: t.to, briefs_moved: briefsMoved });
    return t.to;
  });
}

export async function listSourceVideos(orgId: string, campaignId: string) {
  const { rows } = await getPool().query<{
    id: string; original_filename: string | null; status: string; bytes: string | null; duration_s: string | null; error: string | null;
    created_at: Date; moment_count: number; batch_status: string | null; batch_selected: number | null;
  }>(
    `select v.id, v.original_filename, v.status, v.bytes, v.duration_s, v.error, v.created_at,
            (select count(*)::int from public.moments m where m.source_video_id = v.id) as moment_count,
            gb.status::text as batch_status, gb.selected_count as batch_selected
       from public.source_videos v
       left join lateral (select g.status, g.selected_count from public.generation_batches g
                           where g.source_video_id = v.id order by g.created_at desc limit 1) gb on true
      where v.org_id = $1 and v.campaign_id = $2
      order by v.created_at desc`,
    [orgId, campaignId],
  );
  return rows;
}

/** Ask the brief engine (workstream 3) for a new batch of briefs from a processed source video. */
export async function requestBriefs(user: SessionUser, campaignId: string, sourceVideoId: string): Promise<string> {
  const ctx = await requireBrandContext(user);
  return withTx(async (db) => {
    const c = await getCampaign(ctx.orgId, campaignId, db);
    if (c.status === "completed" || c.status === "cancelled") throw new HttpError(409, `the campaign is ${c.status}`);
    const { rows } = await db.query<{ status: string }>(
      "select status from public.source_videos where id = $1 and org_id = $2 and campaign_id = $3",
      [sourceVideoId, ctx.orgId, campaignId],
    );
    if (!rows[0]) throw new HttpError(404, "video not found");
    if (rows[0].status !== "ready") throw new HttpError(409, "the video is still processing");
    const jobId = await enqueueJob(db, "generate.briefs", { campaign_id: campaignId, source_video_id: sourceVideoId }, {
      orgId: ctx.orgId,
      dedupeKey: `generate.briefs:${sourceVideoId}`,
    });
    await audit(db, user, ctx.orgId, "briefs.requested", "source_video", sourceVideoId, { job_id: jobId });
    return jobId;
  });
}
