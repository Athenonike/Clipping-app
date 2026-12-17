import "server-only";
import type { Platform } from "@clipping/contracts";
import { HttpError } from "../errors";

/**
 * OAuth for creators' own social accounts. Creators sign in to the platform and grant us read
 * (and later publish) access to their account. Endpoints checked against the platforms' docs, Dec 2026:
 *   Instagram: Business Login for Instagram (instagram.com/oauth/authorize, api.instagram.com token,
 *              graph.instagram.com long-lived exchange and refresh)
 *   TikTok:    Login Kit for Web v2 (tiktok.com/v2/auth/authorize, open.tiktokapis.com/v2/oauth/token)
 *   YouTube:   Google OAuth 2.0 web server flow with offline access
 * Publish scopes (instagram_business_content_publish, video.publish, youtube.upload) are added by
 * workstream 10 once each app review clears; until then we ask only for what vetting and metrics need.
 *
 * Without platform keys, OAUTH_MODE=mock swaps in a local stand-in (see mockProvider) so the whole
 * portal runs end to end. Mock mode refuses to run when NODE_ENV=production.
 */

export interface TokenSet {
  accessToken: string;
  refreshToken: string | null;
  /** Absolute expiry of the access token, if the platform gives one. */
  expiresAt: Date | null;
  scopes: string[];
}

export interface PlatformProfile {
  platformAccountId: string;
  handle: string | null;
  isProfessional: boolean | null;
  followerCount: number | null;
}

export interface OAuthProvider {
  platform: Platform;
  authorizeUrl(state: string, redirectUri: string): string;
  exchangeCode(code: string, redirectUri: string): Promise<TokenSet>;
  refresh(tokens: { accessToken: string; refreshToken: string | null }): Promise<TokenSet>;
  profile(accessToken: string): Promise<PlatformProfile>;
}

type Fetch = typeof fetch;

const SCOPES: Record<Platform, string[]> = {
  instagram: ["instagram_business_basic", "instagram_business_manage_insights"],
  tiktok: ["user.info.basic", "user.info.profile", "user.info.stats", "video.list"],
  youtube: ["https://www.googleapis.com/auth/youtube.readonly", "https://www.googleapis.com/auth/yt-analytics.readonly"],
};

const ENV: Record<Platform, { id: string; secret: string }> = {
  instagram: { id: "INSTAGRAM_APP_ID", secret: "INSTAGRAM_APP_SECRET" },
  tiktok: { id: "TIKTOK_CLIENT_KEY", secret: "TIKTOK_CLIENT_SECRET" },
  youtube: { id: "GOOGLE_CLIENT_ID", secret: "GOOGLE_CLIENT_SECRET" },
};

function creds(platform: Platform) {
  const id = process.env[ENV[platform].id];
  const secret = process.env[ENV[platform].secret];
  if (!id || !secret) {
    throw new HttpError(503, `${platform} sign-in is not configured: set ${ENV[platform].id} and ${ENV[platform].secret}, or OAUTH_MODE=mock for local development`);
  }
  return { id, secret };
}

async function json<T>(res: Response, what: string): Promise<T> {
  const text = await res.text();
  let body: unknown;
  try {
    body = JSON.parse(text);
  } catch {
    body = text;
  }
  if (!res.ok) throw new HttpError(502, `${what} failed (${res.status}): ${typeof body === "string" ? body.slice(0, 200) : JSON.stringify(body).slice(0, 200)}`);
  return body as T;
}

const expiry = (seconds: number | undefined | null) => (seconds ? new Date(Date.now() + seconds * 1000) : null);
const form = (o: Record<string, string>) => new URLSearchParams(o);

export function instagramProvider(f: Fetch = fetch): OAuthProvider {
  return {
    platform: "instagram",
    authorizeUrl(state, redirectUri) {
      const u = new URL("https://www.instagram.com/oauth/authorize");
      u.search = form({ client_id: creds("instagram").id, redirect_uri: redirectUri, response_type: "code", scope: SCOPES.instagram.join(","), state }).toString();
      return u.toString();
    },
    async exchangeCode(code, redirectUri) {
      const { id, secret } = creds("instagram");
      // Instagram appends "#_" to the code in some redirects.
      const clean = code.replace(/#_$/, "");
      const short = await json<{ access_token?: string; data?: { access_token: string; permissions?: string | string[] }[] }>(
        await f("https://api.instagram.com/oauth/access_token", {
          method: "POST",
          body: form({ client_id: id, client_secret: secret, grant_type: "authorization_code", redirect_uri: redirectUri, code: clean }),
        }),
        "Instagram code exchange",
      );
      const shortToken = short.data?.[0]?.access_token ?? short.access_token;
      if (!shortToken) throw new HttpError(502, "Instagram returned no access token");
      const perms = short.data?.[0]?.permissions;
      const long = await json<{ access_token: string; expires_in: number }>(
        await f(`https://graph.instagram.com/access_token?${form({ grant_type: "ig_exchange_token", client_secret: secret, access_token: shortToken })}`),
        "Instagram long-lived token exchange",
      );
      return {
        accessToken: long.access_token,
        refreshToken: null, // Instagram refreshes the long-lived access token itself.
        expiresAt: expiry(long.expires_in),
        scopes: Array.isArray(perms) ? perms : typeof perms === "string" ? perms.split(",") : SCOPES.instagram,
      };
    },
    async refresh({ accessToken }) {
      const r = await json<{ access_token: string; expires_in: number }>(
        await f(`https://graph.instagram.com/refresh_access_token?${form({ grant_type: "ig_refresh_token", access_token: accessToken })}`),
        "Instagram token refresh",
      );
      return { accessToken: r.access_token, refreshToken: null, expiresAt: expiry(r.expires_in), scopes: SCOPES.instagram };
    },
    async profile(accessToken) {
      const p = await json<{ user_id?: string; id: string; username?: string; account_type?: string; followers_count?: number }>(
        await f(`https://graph.instagram.com/me?${form({ fields: "user_id,username,account_type,followers_count", access_token: accessToken })}`),
        "Instagram profile",
      );
      return {
        platformAccountId: String(p.user_id ?? p.id),
        handle: p.username ?? null,
        isProfessional: p.account_type ? p.account_type !== "PERSONAL" : null,
        followerCount: p.followers_count ?? null,
      };
    },
  };
}

export function tiktokProvider(f: Fetch = fetch): OAuthProvider {
  type Tok = { access_token: string; refresh_token: string; expires_in: number; scope: string; error?: string; error_description?: string };
  const toSet = (t: Tok): TokenSet => {
    if (t.error) throw new HttpError(502, `TikTok: ${t.error_description ?? t.error}`);
    return { accessToken: t.access_token, refreshToken: t.refresh_token, expiresAt: expiry(t.expires_in), scopes: t.scope ? t.scope.split(",") : [] };
  };
  const tokenUrl = "https://open.tiktokapis.com/v2/oauth/token/";
  const headers = { "content-type": "application/x-www-form-urlencoded" };
  return {
    platform: "tiktok",
    authorizeUrl(state, redirectUri) {
      const u = new URL("https://www.tiktok.com/v2/auth/authorize/");
      u.search = form({ client_key: creds("tiktok").id, scope: SCOPES.tiktok.join(","), response_type: "code", redirect_uri: redirectUri, state }).toString();
      return u.toString();
    },
    async exchangeCode(code, redirectUri) {
      const { id, secret } = creds("tiktok");
      return toSet(await json<Tok>(await f(tokenUrl, { method: "POST", headers, body: form({ client_key: id, client_secret: secret, code, grant_type: "authorization_code", redirect_uri: redirectUri }) }), "TikTok code exchange"));
    },
    async refresh({ refreshToken }) {
      if (!refreshToken) throw new HttpError(409, "TikTok account has no refresh token; reconnect it");
      const { id, secret } = creds("tiktok");
      return toSet(await json<Tok>(await f(tokenUrl, { method: "POST", headers, body: form({ client_key: id, client_secret: secret, grant_type: "refresh_token", refresh_token: refreshToken }) }), "TikTok token refresh"));
    },
    async profile(accessToken) {
      const r = await json<{ data?: { user?: { open_id: string; username?: string; follower_count?: number } } }>(
        await f("https://open.tiktokapis.com/v2/user/info/?fields=open_id,username,follower_count", { headers: { authorization: `Bearer ${accessToken}` } }),
        "TikTok profile",
      );
      const u = r.data?.user;
      if (!u?.open_id) throw new HttpError(502, "TikTok returned no user");
      // Every TikTok account can be used; there is no personal/professional split for our purposes.
      return { platformAccountId: u.open_id, handle: u.username ?? null, isProfessional: null, followerCount: u.follower_count ?? null };
    },
  };
}

export function youtubeProvider(f: Fetch = fetch): OAuthProvider {
  type Tok = { access_token: string; refresh_token?: string; expires_in: number; scope?: string };
  const toSet = (t: Tok, prevRefresh: string | null = null): TokenSet => ({
    accessToken: t.access_token,
    refreshToken: t.refresh_token ?? prevRefresh,
    expiresAt: expiry(t.expires_in),
    scopes: t.scope ? t.scope.split(" ") : SCOPES.youtube,
  });
  return {
    platform: "youtube",
    authorizeUrl(state, redirectUri) {
      const u = new URL("https://accounts.google.com/o/oauth2/v2/auth");
      u.search = form({
        client_id: creds("youtube").id, redirect_uri: redirectUri, response_type: "code", scope: SCOPES.youtube.join(" "),
        access_type: "offline", prompt: "consent", include_granted_scopes: "true", state,
      }).toString();
      return u.toString();
    },
    async exchangeCode(code, redirectUri) {
      const { id, secret } = creds("youtube");
      return toSet(await json<Tok>(await f("https://oauth2.googleapis.com/token", { method: "POST", body: form({ client_id: id, client_secret: secret, code, grant_type: "authorization_code", redirect_uri: redirectUri }) }), "Google code exchange"));
    },
    async refresh({ refreshToken }) {
      if (!refreshToken) throw new HttpError(409, "YouTube account has no refresh token; reconnect it");
      const { id, secret } = creds("youtube");
      return toSet(await json<Tok>(await f("https://oauth2.googleapis.com/token", { method: "POST", body: form({ client_id: id, client_secret: secret, grant_type: "refresh_token", refresh_token: refreshToken }) }), "Google token refresh"), refreshToken);
    },
    async profile(accessToken) {
      const r = await json<{ items?: { id: string; snippet?: { customUrl?: string; title?: string }; statistics?: { subscriberCount?: string; hiddenSubscriberCount?: boolean } }[] }>(
        await f("https://www.googleapis.com/youtube/v3/channels?part=snippet,statistics&mine=true", { headers: { authorization: `Bearer ${accessToken}` } }),
        "YouTube channel",
      );
      const ch = r.items?.[0];
      if (!ch) throw new HttpError(422, "This Google account has no YouTube channel");
      const subs = ch.statistics?.hiddenSubscriberCount ? null : Number(ch.statistics?.subscriberCount ?? NaN);
      return {
        platformAccountId: ch.id,
        handle: ch.snippet?.customUrl?.replace(/^@/, "") ?? ch.snippet?.title ?? null,
        isProfessional: null,
        followerCount: subs !== null && Number.isFinite(subs) ? subs : null,
      };
    },
  };
}

/**
 * Local stand-in. The "authorize" step is our own /creator/connect/mock page, where you type a
 * handle; the code it returns is the handle. Handles containing "bot" come back with bot-like
 * stats in the vetting job, and handles containing "personal" as a personal Instagram account.
 */
export function mockProvider(platform: Platform): OAuthProvider {
  const handleOf = (token: string) => token.replace(/^mock-token:/, "");
  return {
    platform,
    authorizeUrl(state, redirectUri) {
      return `/creator/connect/mock?${form({ platform, state, redirect_uri: redirectUri })}`;
    },
    async exchangeCode(code) {
      const handle = code.replace(/^mock:/, "").replace(/[^A-Za-z0-9._]/g, "").slice(0, 30) || "creator";
      return { accessToken: `mock-token:${handle}`, refreshToken: `mock-refresh:${handle}`, expiresAt: new Date(Date.now() + 3600_000), scopes: SCOPES[platform] };
    },
    async refresh({ accessToken }) {
      return { accessToken, refreshToken: `mock-refresh:${handleOf(accessToken)}`, expiresAt: new Date(Date.now() + 3600_000), scopes: SCOPES[platform] };
    },
    async profile(accessToken) {
      const handle = handleOf(accessToken);
      let h = 0;
      for (const ch of handle) h = (h * 31 + ch.charCodeAt(0)) >>> 0;
      return {
        // The "mock_" prefix tells the vetting job to use synthetic stats instead of calling the platform.
        platformAccountId: `mock_${platform}_${handle.toLowerCase()}`,
        handle,
        isProfessional: platform === "instagram" ? !handle.includes("personal") : null,
        followerCount: 2_000 + (h % 200_000),
      };
    },
  };
}

export function oauthMode(): "live" | "mock" {
  if (process.env.OAUTH_MODE !== "mock") return "live";
  if (process.env.NODE_ENV === "production" && process.env.ALLOW_MOCK_OAUTH_IN_PRODUCTION !== "1") {
    throw new HttpError(503, "OAUTH_MODE=mock is not allowed in production");
  }
  return "mock";
}

export function providerFor(platform: Platform): OAuthProvider {
  if (oauthMode() === "mock") return mockProvider(platform);
  switch (platform) {
    case "instagram": return instagramProvider();
    case "tiktok": return tiktokProvider();
    case "youtube": return youtubeProvider();
  }
}

export function isPlatform(p: string): p is Platform {
  return p === "instagram" || p === "tiktok" || p === "youtube";
}
