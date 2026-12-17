import "server-only";
import { getPool } from "../db";
import { HttpError } from "../errors";
import type { SessionUser } from "../auth";
import type { CreatorTier } from "./config";

/** Admin override of an account's tier, with a logged reason. Appends to account_vetting; never edits it. */
export async function overrideVetting(admin: SessionUser, socialAccountId: string, tier: CreatorTier, reason: string): Promise<CreatorTier> {
  if (admin.role !== "admin") throw new HttpError(403, "admins only");
  if (!["a", "b", "c", "rejected"].includes(tier)) throw new HttpError(400, "tier must be a, b, c or rejected");
  const why = reason.trim();
  if (why.length < 5) throw new HttpError(400, "Give a reason for the override.");
  const pool = getPool();
  const client = await pool.connect();
  try {
    await client.query("begin");
    const { rows } = await client.query<{ org_id: string; creator_id: string; metrics: unknown; bot_risk: number | null }>(
      `select s.org_id, s.creator_id,
              coalesce((select v.metrics from public.account_vetting v where v.social_account_id = s.id order by v.created_at desc limit 1), '{}'::jsonb) as metrics,
              (select v.bot_risk from public.account_vetting v where v.social_account_id = s.id order by v.created_at desc limit 1) as bot_risk
         from public.social_accounts s where s.id = $1`,
      [socialAccountId],
    );
    const s = rows[0];
    if (!s) throw new HttpError(404, "account not found");
    await client.query(
      `insert into public.account_vetting (org_id, social_account_id, metrics, tier, bot_risk, computed_by, override_reason, decided_by, created_at)
       values ($1, $2, $3, $4, $5, 'admin', $6, $7, clock_timestamp())`,
      [s.org_id, socialAccountId, s.metrics, tier, s.bot_risk, why, admin.id],
    );
    await client.query(
      "insert into public.audit_log (org_id, actor_id, action, subject_type, subject_id, data) values ($1, $2, 'vetting.override', 'social_account', $3, $4)",
      [s.org_id, admin.id, socialAccountId, { tier, reason: why }],
    );
    const { rows: t } = await client.query<{ tier: CreatorTier }>("select public.refresh_creator_tier($1) as tier", [s.creator_id]);
    await client.query("commit");
    return t[0]!.tier;
  } catch (err) {
    await client.query("rollback");
    throw err;
  } finally {
    client.release();
  }
}
