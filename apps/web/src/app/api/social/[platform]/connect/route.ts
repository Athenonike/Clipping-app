import { NextResponse } from "next/server";
import { errorResponse, HttpError, requireApiRole } from "@/lib/auth";
import { isPlatform, providerFor } from "@/lib/creator/oauth";
import { callbackUri, newState, OAUTH_STATE_COOKIE, OAUTH_STATE_TTL_S } from "@/lib/creator/oauth-state";

/** Start connecting a creator's own Instagram, TikTok or YouTube account. */
export async function GET(_: Request, { params }: { params: Promise<{ platform: string }> }) {
  try {
    await requireApiRole("creator");
    const { platform } = await params;
    if (!isPlatform(platform)) throw new HttpError(404, "unknown platform");
    const { state, cookie } = newState(platform);
    const target = providerFor(platform).authorizeUrl(state, callbackUri(platform));
    const res = NextResponse.redirect(new URL(target, callbackUri(platform)));
    res.cookies.set(OAUTH_STATE_COOKIE, cookie, {
      httpOnly: true, sameSite: "lax", secure: process.env.NODE_ENV === "production", maxAge: OAUTH_STATE_TTL_S, path: "/api/social",
    });
    return res;
  } catch (err) {
    return errorResponse(err);
  }
}
