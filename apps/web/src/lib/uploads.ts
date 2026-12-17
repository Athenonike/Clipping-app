import "server-only";
import { validate, type UploadRequest, type UploadTicket } from "@clipping/contracts";
import { enqueueJob, getPool, R2_KEY } from "./db";
import type { SessionUser } from "./auth";
import { HttpError } from "./errors";
import { objectSize, presignPut } from "./storage";

const UPLOAD_TTL_S = 900;

/** Pick the brand org the upload belongs to. Brands have one org; admins must name a campaign. */
async function resolveOrg(user: SessionUser, campaignId: string | null | undefined): Promise<string> {
  if (campaignId) {
    const { rows } = await getPool().query<{ org_id: string }>("select org_id from public.campaigns where id = $1", [campaignId]);
    const org = rows[0]?.org_id;
    if (!org || (user.role !== "admin" && !user.orgIds.includes(org))) throw new HttpError(404, "campaign not found");
    return org;
  }
  const { rows } = await getPool().query<{ id: string }>(
    "select id from public.orgs where id = any($1::uuid[]) and kind = 'brand' order by created_at limit 1",
    [user.orgIds],
  );
  if (!rows[0]) throw new HttpError(403, "uploads need a brand org");
  return rows[0].id;
}

export async function createUpload(user: SessionUser, body: unknown): Promise<UploadTicket> {
  const req = validate<UploadRequest>("UploadRequest", body);
  const orgId = await resolveOrg(user, req.campaign_id);
  const id = crypto.randomUUID();
  const key = R2_KEY.source(orgId, id, req.filename);
  await getPool().query(
    `insert into public.source_videos (id, org_id, campaign_id, uploaded_by, r2_key, original_filename, content_type, bytes, status)
     values ($1, $2, $3, $4, $5, $6, $7, $8, 'pending_upload')`,
    [id, orgId, req.campaign_id ?? null, user.id, key, req.filename, req.content_type, req.bytes],
  );
  return {
    source_video_id: id,
    upload_url: await presignPut(key, req.content_type, UPLOAD_TTL_S),
    r2_key: key,
    expires_at: new Date(Date.now() + UPLOAD_TTL_S * 1000).toISOString(),
  };
}

/** Confirm the object landed in R2, mark the video uploaded and queue ingest (workstream 2). */
export async function completeUpload(user: SessionUser, sourceVideoId: string): Promise<{ source_video_id: string; job_id: string }> {
  const pool = getPool();
  const { rows } = await pool.query<{ org_id: string; r2_key: string; status: string }>(
    "select org_id, r2_key, status from public.source_videos where id = $1",
    [sourceVideoId],
  );
  const v = rows[0];
  if (!v || (user.role !== "admin" && !user.orgIds.includes(v.org_id))) throw new HttpError(404, "upload not found");
  if (v.status !== "pending_upload" && v.status !== "uploaded") throw new HttpError(409, `upload is already ${v.status}`);

  const size = await objectSize(v.r2_key);
  if (size === null) throw new HttpError(409, "file not found in storage yet");

  const client = await pool.connect();
  try {
    await client.query("begin");
    await client.query("update public.source_videos set status = 'uploaded', bytes = $2 where id = $1", [sourceVideoId, size]);
    const jobId = await enqueueJob(client, "ingest.video", { source_video_id: sourceVideoId }, { orgId: v.org_id, dedupeKey: `ingest.video:${sourceVideoId}` });
    await client.query("commit");
    return { source_video_id: sourceVideoId, job_id: jobId };
  } catch (err) {
    await client.query("rollback");
    throw err;
  } finally {
    client.release();
  }
}
