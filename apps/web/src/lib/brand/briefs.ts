import "server-only";
import { validate, type BriefContent } from "@clipping/contracts";
import { getPool } from "../db";
import type { SessionUser } from "../auth";
import { HttpError } from "../errors";
import { FormError } from "./campaign-form";
import { audit, getCampaign, requireBrandContext, withTx } from "./campaigns";

export type BriefStatus = "draft" | "approved" | "rejected" | "open" | "closed";

export type BriefListRow = {
  id: string;
  status: BriefStatus;
  content: BriefContent;
  predicted_band: "low" | "medium" | "high" | null;
  experiment_arm: string | null;
  predicted_lift: number | null;
  reasons: unknown[] | null;
  approved_at: Date | null;
  updated_at: Date;
  assignment_count: number;
};

export async function listBriefs(orgId: string, campaignId: string): Promise<BriefListRow[]> {
  const { rows } = await getPool().query<BriefListRow>(
    `select b.id, b.status, b.content, b.predicted_band, b.experiment_arm, b.approved_at, b.updated_at,
            p.predicted_lift, p.reasons,
            (select count(*)::int from public.assignments a where a.brief_id = b.id) as assignment_count
       from public.briefs b
       left join public.predictions p on p.id = b.prediction_id
      where b.org_id = $1 and b.campaign_id = $2
      order by case b.status when 'draft' then 0 when 'approved' then 1 when 'open' then 2 when 'rejected' then 3 else 4 end,
               p.predicted_lift desc nulls last, b.created_at`,
    [orgId, campaignId],
  );
  return rows;
}

export type BriefDecision = "approve" | "reject";

/**
 * Approve or reject briefs. Approving on an active campaign publishes the brief straight to creators
 * ("open"); otherwise it waits as "approved" until launch. Briefs a creator already took are left alone.
 * Returns how many briefs changed.
 */
export async function decideBriefs(user: SessionUser, campaignId: string, briefIds: string[], decision: BriefDecision, reason?: string): Promise<number> {
  if (!briefIds.length) return 0;
  if (briefIds.some((id) => !/^[0-9a-f-]{36}$/i.test(id))) throw new HttpError(400, "bad brief id");
  const ctx = await requireBrandContext(user);
  return withTx(async (db) => {
    const c = await getCampaign(ctx.orgId, campaignId, db);
    if (c.status === "completed" || c.status === "cancelled") throw new HttpError(409, `the campaign is ${c.status}`);
    const to = decision === "reject" ? "rejected" : c.status === "active" ? "open" : "approved";
    const from = decision === "reject" ? ["draft", "approved", "open"] : ["draft", "rejected"];
    const { rows } = await db.query<{ id: string }>(
      `update public.briefs b
          set status = $1::public.brief_status,
              approved_by = case when $1 = 'rejected' then null else $2::uuid end,
              approved_at = case when $1 = 'rejected' then null else now() end
        where b.org_id = $3 and b.campaign_id = $4 and b.id = any($5::uuid[]) and b.status::text = any($6::text[])
          and not exists (select 1 from public.assignments a where a.brief_id = b.id)
        returning b.id`,
      [to, user.id, ctx.orgId, campaignId, briefIds, from],
    );
    for (const r of rows) await audit(db, user, ctx.orgId, decision === "approve" ? "brief.approved" : "brief.rejected", "brief", r.id, { to, ...(reason ? { reason } : {}) });
    return rows.length;
  });
}

const lines = (s: string) => s.split("\n").map((x) => x.trim()).filter(Boolean);

/**
 * Apply the edit form to a brief's content. Only the creative fields are editable; the source clip, hook
 * type and format stay as the engine chose them, so the learning chain still describes the brief.
 * Shots are one per line, optionally ending in "(5s)".
 */
export function applyBriefEdit(current: BriefContent, form: FormData | Record<string, string>): BriefContent {
  const get = (k: string) => String((form instanceof FormData ? form.get(k) : form[k]) ?? "").trim();
  const shots = lines(get("shots")).map((l) => {
    const m = /^(.*?)\s*\((\d+(?:\.\d+)?)\s*s\)$/.exec(l);
    return m ? { description: m[1]!, duration_s: Number(m[2]) } : { description: l };
  });
  const target = get("target_length_s");
  const next = {
    ...current,
    hook_line: get("hook_line"),
    shots: shots as BriefContent["shots"],
    on_screen_text: lines(get("on_screen_text")),
    caption: get("caption") || undefined,
    cta: get("cta"),
    disclosure: get("disclosure"),
    target_length_s: target ? Number(target) : undefined,
  };
  for (const k of Object.keys(next) as (keyof BriefContent)[]) if (next[k] === undefined) delete next[k];
  const errors: Record<string, string> = {};
  if (!next.hook_line) errors.hook_line = "required";
  if (!next.shots.length) errors.shots = "at least one shot";
  if (!next.cta) errors.cta = "required";
  if (!next.disclosure) errors.disclosure = "required: creators must label the post as paid";
  if (target && !(Number(target) > 0)) errors.target_length_s = "seconds, more than 0";
  if (Object.keys(errors).length) throw new FormError(errors);
  return validate<BriefContent>("BriefContent", next);
}

/** Edit a brief nobody has taken yet. The previous content is kept in the audit log. */
export async function editBrief(user: SessionUser, campaignId: string, briefId: string, form: FormData | Record<string, string>): Promise<void> {
  const ctx = await requireBrandContext(user);
  await withTx(async (db) => {
    await getCampaign(ctx.orgId, campaignId, db);
    const { rows } = await db.query<{ content: BriefContent; status: BriefStatus; taken: boolean }>(
      `select b.content, b.status, exists (select 1 from public.assignments a where a.brief_id = b.id) as taken
         from public.briefs b where b.id = $1 and b.org_id = $2 and b.campaign_id = $3 for update`,
      [briefId, ctx.orgId, campaignId],
    );
    const b = rows[0];
    if (!b) throw new HttpError(404, "brief not found");
    if (b.taken || b.status === "closed") throw new HttpError(409, "a creator already took this brief");
    const next = applyBriefEdit(b.content, form);
    await db.query("update public.briefs set content = $1 where id = $2 and org_id = $3", [JSON.stringify(next), briefId, ctx.orgId]);
    await audit(db, user, ctx.orgId, "brief.edited", "brief", briefId, { before: b.content, after: next });
  });
}
