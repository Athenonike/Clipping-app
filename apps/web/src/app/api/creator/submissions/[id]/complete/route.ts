import { errorResponse, requireApiRole } from "@/lib/auth";
import { completeCutUpload } from "@/lib/creator/submissions";

/** The cut is in storage: queue the duplicate check and review. */
export async function POST(_: Request, { params }: { params: Promise<{ id: string }> }) {
  try {
    const user = await requireApiRole("creator");
    const { id } = await params;
    return Response.json(await completeCutUpload(user, id));
  } catch (err) {
    return errorResponse(err);
  }
}
