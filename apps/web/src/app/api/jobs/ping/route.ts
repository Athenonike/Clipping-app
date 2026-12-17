import { errorResponse, requireApiRole } from "@/lib/auth";
import { enqueueJob, getPool } from "@/lib/db";

/** Admin-only: enqueue a system.ping job to check the media worker end to end. */
export async function POST() {
  try {
    await requireApiRole("admin");
    const id = await enqueueJob(getPool(), "system.ping", { nonce: crypto.randomUUID() }, { maxAttempts: 1 });
    return Response.json({ id }, { status: 201 });
  } catch (err) {
    return errorResponse(err);
  }
}
