import { errorResponse, requireApiRole } from "@/lib/auth";
import { createUpload } from "@/lib/uploads";

/** Start an upload: returns a signed R2 PUT URL (UploadTicket contract). */
export async function POST(request: Request) {
  try {
    const user = await requireApiRole("brand");
    return Response.json(await createUpload(user, await request.json()), { status: 201 });
  } catch (err) {
    return errorResponse(err);
  }
}
