import { errorResponse, requireApiRole } from "@/lib/auth";
import { completeUpload } from "@/lib/uploads";

export async function POST(_: Request, { params }: { params: Promise<{ id: string }> }) {
  try {
    const user = await requireApiRole("brand");
    const { id } = await params;
    return Response.json(await completeUpload(user, id));
  } catch (err) {
    return errorResponse(err);
  }
}
