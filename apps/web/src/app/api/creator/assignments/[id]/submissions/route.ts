import { errorResponse, requireApiRole } from "@/lib/auth";
import { createCutUpload } from "@/lib/creator/submissions";

/** Start uploading the creator's cut for an accepted brief: returns a signed PUT URL. */
export async function POST(request: Request, { params }: { params: Promise<{ id: string }> }) {
  try {
    const user = await requireApiRole("creator");
    const { id } = await params;
    return Response.json(await createCutUpload(user, id, await request.json()), { status: 201 });
  } catch (err) {
    return errorResponse(err);
  }
}
