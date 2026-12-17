// End-to-end check of the foundation's "done when": a test job round-trips web -> Postgres queue ->
// media worker -> web, and a brand upload lands in S3-compatible storage and queues ingest.
// Needs: a migrated DATABASE_URL (pnpm db:test-reset), an S3 endpoint (S3_ENDPOINT_URL + R2_* keys,
// MinIO or moto locally), and uv. Enabled with E2E=1; CI sets it.
import { execFileSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { CreateBucketCommand } from "@aws-sdk/client-s3";
import { afterAll, beforeAll, describe, expect, it } from "vitest";
import { enqueueJob, getJob, getPool } from "@clipping/db";
import type { SessionUser } from "@/lib/auth";
import { completeUpload, createUpload } from "@/lib/uploads";
import { bucket, r2 } from "@/lib/storage";

const d = process.env.E2E ? describe : describe.skip;
const mediaDir = fileURLToPath(new URL("../../../services/media", import.meta.url));

function runWorkerOnce() {
  execFileSync("uv", ["run", "--project", mediaDir, "media-worker", "--once", "--types", "system.ping"], {
    cwd: mediaDir,
    env: { ...process.env, WORKER_ID: "e2e-worker" },
    stdio: "inherit",
  });
}

d("foundation end to end", () => {
  beforeAll(async () => {
    try {
      await r2().send(new CreateBucketCommand({ Bucket: bucket() }));
    } catch (err) {
      if (!/BucketAlready|already/i.test(String((err as Error).name) + String((err as Error).message))) throw err;
    }
  });
  afterAll(async () => {
    await getPool().end();
  });

  it("round-trips a system.ping job through the media worker", async () => {
    const nonce = crypto.randomUUID();
    const id = await enqueueJob(getPool(), "system.ping", { nonce });
    runWorkerOnce();
    const job = await getJob<"system.ping">(getPool(), id);
    expect(job?.status).toBe("succeeded");
    expect(job?.result).toMatchObject({ nonce, worker: "e2e-worker" });
  });

  it("uploads a file to storage and queues ingest", async () => {
    const email = `brand-${crypto.randomUUID()}@test.local`;
    const { rows } = await getPool().query<{ id: string }>(
      "insert into auth.users (email, raw_user_meta_data) values ($1, $2) returning id",
      [email, JSON.stringify({ role: "brand", org_name: "E2E Apps" })],
    );
    const userId = rows[0]!.id;
    const orgs = await getPool().query<{ org_id: string }>("select org_id from memberships where user_id = $1", [userId]);
    const user: SessionUser = { id: userId, email, role: "brand", displayName: "e2e", orgIds: orgs.rows.map((r) => r.org_id), creatorId: null };

    const body = new Uint8Array(1024).fill(7);
    const ticket = await createUpload(user, { filename: "demo clip.mp4", content_type: "video/mp4", bytes: body.byteLength });
    expect(ticket.r2_key).toMatch(new RegExp(`^orgs/${user.orgIds[0]}/source/${ticket.source_video_id}/demo-clip.mp4$`));

    await expect(completeUpload(user, ticket.source_video_id)).rejects.toThrow(/not found in storage/);

    const put = await fetch(ticket.upload_url, { method: "PUT", body, headers: { "content-type": "video/mp4" } });
    expect(put.status).toBe(200);

    const done = await completeUpload(user, ticket.source_video_id);
    const job = await getJob<"ingest.video">(getPool(), done.job_id);
    expect(job?.status).toBe("queued");
    expect(job?.payload).toEqual({ source_video_id: ticket.source_video_id });
    const sv = await getPool().query("select status, bytes from source_videos where id = $1", [ticket.source_video_id]);
    expect(sv.rows[0]).toMatchObject({ status: "uploaded", bytes: "1024" });

    // A different brand cannot complete someone else's upload.
    const stranger: SessionUser = { ...user, id: crypto.randomUUID(), orgIds: [crypto.randomUUID()] };
    await expect(completeUpload(stranger, ticket.source_video_id)).rejects.toThrow(/not found/);
  });
});
