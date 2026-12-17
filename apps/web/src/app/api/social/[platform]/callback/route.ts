import { NextResponse, type NextRequest } from "next/server";
import { HttpError, requireApiRole } from "@/lib/auth";
import { isPlatform } from "@/lib/creator/oauth";
import { appUrl, callbackUri, checkState, OAUTH_STATE_COOKIE } from "@/lib/creator/oauth-state";
import { connectAccount } from "@/lib/creator/social-accounts";

/** The platform sends the creator back here after they approve (or cancel) the connection. */
export async function GET(request: NextRequest, { params }: { params: Promise<{ platform: string }> }) {
  const back = (q: Record<string, string>) => {
    const res = NextResponse.redirect(`${appUrl()}/creator/accounts?${new URLSearchParams(q)}`);
    res.cookies.set(OAUTH_STATE_COOKIE, "", { maxAge: 0, path: "/api/social" });
    return res;
  };
  try {
    const user = await requireApiRole("creator");
    const { platform } = await params;
    if (!isPlatform(platform)) throw new HttpError(404, "unknown platform");
    const q = request.nextUrl.searchParams;
    if (q.get("error")) return back({ error: q.get("error_description") ?? q.get("error_message") ?? "Connection was cancelled." });
    if (!checkState(platform, q.get("state"), request.cookies.get(OAUTH_STATE_COOKIE)?.value)) {
      throw new HttpError(400, "This sign-in link expired. Start the connection again.");
    }
    const code = q.get("code");
    if (!code) throw new HttpError(400, "The platform returned no code.");
    await connectAccount(user, platform, code, callbackUri(platform));
    return back({ connected: platform });
  } catch (err) {
    if (err instanceof HttpError) return back({ error: err.message });
    console.error(err);
    return back({ error: "Something went wrong connecting the account. Try again." });
  }
}
