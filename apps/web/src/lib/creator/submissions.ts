import "server-only";
import { validate, type UploadRequest } from "@clipping/contracts";
import { enqueueJob, getPool, R2_KEY } from "../db";
import { HttpError } from "../errors";
import type { SessionUser } from "../auth";
import { objectSize, presignPut } from "../storage";
import { requireCreator } from "./social-accounts";

const UPLOAD_TTL_S = 900;
const MAX_CUT_BYTES = 1024 * 1024 * 1024; // 1 GB: a 90-second 4K cut fits comfortably.

export interface CutUploadTicket {
  submission_id: string;
  upload_url: string;
  r2_key: string;
  expires_at: string;
}

/** Start uploading a cut for an accepted brief. Stored under the brand's org, like everything else on the campaign. */
export async function createCutUpload(user: SessionUser, assignmentId: string, body: unknown): Promise<CutUploadTicket> {
  const creatorId = requireCreator(user);
  const req = validate<UploadRequest>("UploadRequest", body);
  if (!req.content_type.startsWith("video/")) throw new HttpError(400, "Upload a video file.");
  if (req.bytes > MAX_CUT_BYTES) throw new HttpError(413, "That file is over 1 GB. Export at 1080p and try again.");

  const pool = getPool();
  const { rows } = await pool.query<{ org_id: string; status: string; in_review: boolean }>(
    `select a.org_id, a.status,
            exists (select 1 from public.submissions s where s.assignment_id = a.id and s.status in ('checking', 'needs_review', 'approved')) as in_review
       from public.assignments a where a.id = $1 and a.creator_id = $2`,
    [assignmentId, creatorId],
  );
  const a = rows[0];
  if (!a) throw new HttpError(404, "assignment not found");
  if (!["accepted", "cut_submitted"].includes(a.status)) throw new HttpError(409, `You can't upload a cut while this brief is ${a.status}.`);
  if (a.in_review) throw new HttpError(409, "Your last cut is still being checked. Wait for the review before uploading another.");

  const id = crypto.randomUUID();
  const key = R2_KEY.submission(a.org_id, id, req.filename);
  await pool.query(
    "insert into public.submissions (id, org_id, assignment_id, creator_id, r2_key, bytes, status) values ($1, $2, $3, $4, $5, $6, 'uploaded')",
    [id, a.org_id, assignmentId, creatorId, key, req.bytes],
  );
  return {
    submission_id: id,
    upload_url: await presignPut(key, req.content_type, UPLOAD_TTL_S),
    r2_key: key,
    expires_at: new Date(Date.now() + UPLOAD_TTL_S * 1000).toISOString(),
  };
}

/** The file is in storage: send the cut to the duplicate check and review (workstream 6). */
export async function completeCutUpload(user: SessionUser, submissionId: string): Promise<{ submission_id: string; job_id: string }> {
  const creatorId = requireCreator(user);
  const pool = getPool();
  const { rows } = await pool.query<{ org_id: string; r2_key: string; status: string; assignment_id: string }>(
    "select org_id, r2_key, status, assignment_id from public.submissions where id = $1 and creator_id = $2",
    [submissionId, creatorId],
  );
  const s = rows[0];
  if (!s) throw new HttpError(404, "upload not found");
  if (s.status !== "uploaded") throw new HttpError(409, `upload is already ${s.status}`);
  const size = await objectSize(s.r2_key);
  if (size === null) throw new HttpError(409, "file not found in storage yet");

  const client = await pool.connect();
  try {
    await client.query("begin");
    await client.query("update public.submissions set status = 'checking', bytes = $2 where id = $1", [submissionId, size]);
    await client.query("update public.assignments set status = 'cut_submitted' where id = $1 and status in ('accepted', 'cut_submitted')", [s.assignment_id]);
    const jobId = await enqueueJob(client, "fingerprint.submission", { submission_id: submissionId }, { orgId: s.org_id, dedupeKey: `fingerprint.submission:${submissionId}` });
    await client.query("commit");
    return { submission_id: submissionId, job_id: jobId };
  } catch (err) {
    await client.query("rollback");
    throw err;
  } finally {
    client.release();
  }
}
