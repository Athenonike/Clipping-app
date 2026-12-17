import { errorResponse, HttpError, requireApiRole } from "@/lib/auth";
import { getJob, getPool } from "@/lib/db";

/** Job status for its org's members and admins. */
export async function GET(_: Request, { params }: { params: Promise<{ id: string }> }) {
  try {
    const user = await requireApiRole("brand", "creator");
    const { id } = await params;
    if (!/^[0-9a-f-]{36}$/i.test(id)) throw new HttpError(404, "job not found");
    const job = await getJob(getPool(), id);
    if (!job || (user.role !== "admin" && (!job.org_id || !user.orgIds.includes(job.org_id)))) throw new HttpError(404, "job not found");
    return Response.json(job);
  } catch (err) {
    return errorResponse(err);
  }
}
