import { randomBytes, timingSafeEqual } from "node:crypto";
import type { Platform } from "@clipping/contracts";

/** CSRF protection for the OAuth round trip: a random state echoed by the platform must match our cookie. */
export const OAUTH_STATE_COOKIE = "social_oauth_state";
export const OAUTH_STATE_TTL_S = 600;

export function newState(platform: Platform): { state: string; cookie: string } {
  const state = randomBytes(24).toString("base64url");
  return { state, cookie: `${platform}.${state}` };
}

export function checkState(platform: Platform, returned: string | null, cookie: string | undefined): boolean {
  if (!returned || !cookie) return false;
  const expected = Buffer.from(cookie);
  const got = Buffer.from(`${platform}.${returned}`);
  return expected.length === got.length && timingSafeEqual(expected, got);
}

export const appUrl = () => (process.env.NEXT_PUBLIC_APP_URL ?? "http://localhost:3000").replace(/\/$/, "");
export const callbackUri = (platform: Platform) => `${appUrl()}/api/social/${platform}/callback`;
