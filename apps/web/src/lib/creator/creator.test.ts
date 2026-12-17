import { afterEach, describe, expect, it, vi } from "vitest";
import { dailyPostCap } from "./config";
import { estimatePostCents } from "./earnings";
import { eligibility } from "./marketplace";
import { instagramProvider, mockProvider, oauthMode, tiktokProvider, youtubeProvider } from "./oauth";
import { checkState, newState } from "./oauth-state";
import { ownershipFromUrl, parsePostUrl } from "./post-url";
import { parseProfile } from "./profile";

afterEach(() => {
  vi.unstubAllEnvs();
});

describe("parsePostUrl", () => {
  it("reads Instagram reels with and without a handle", () => {
    expect(parsePostUrl("https://www.instagram.com/reel/C9xYz_12AbC/?igsh=abc")).toEqual({
      platform: "instagram", postId: "C9xYz_12AbC", handle: null, url: "https://www.instagram.com/reel/C9xYz_12AbC/",
    });
    expect(parsePostUrl("https://instagram.com/maya.makes/reel/C9xYz_12AbC").handle).toBe("maya.makes");
  });
  it("reads TikTok videos and keeps the handle", () => {
    const p = parsePostUrl("https://www.tiktok.com/@Maya.Makes/video/7412345678901234567?is_from_webapp=1");
    expect(p).toMatchObject({ platform: "tiktok", postId: "7412345678901234567", handle: "maya.makes" });
    expect(p.url).toBe("https://www.tiktok.com/@maya.makes/video/7412345678901234567");
  });
  it("reads YouTube Shorts, youtu.be and watch links", () => {
    for (const u of ["https://youtube.com/shorts/dQw4w9WgXcQ?si=x", "https://youtu.be/dQw4w9WgXcQ", "https://m.youtube.com/watch?v=dQw4w9WgXcQ"]) {
      expect(parsePostUrl(u)).toMatchObject({ platform: "youtube", postId: "dQw4w9WgXcQ", url: "https://www.youtube.com/shorts/dQw4w9WgXcQ" });
    }
  });
  it("rejects short links, profiles and other sites with a fix", () => {
    expect(() => parsePostUrl("https://vm.tiktok.com/ZM123/")).toThrow(/short share link/);
    expect(() => parsePostUrl("https://www.tiktok.com/@maya")).toThrow(/video itself/);
    expect(() => parsePostUrl("https://www.instagram.com/maya/")).toThrow(/Reel itself/);
    expect(() => parsePostUrl("https://x.com/maya/status/1")).toThrow(/only track/);
    expect(() => parsePostUrl("not a url")).toThrow(/isn't a link/);
  });
  it("checks ownership only when the URL names a handle", () => {
    const tt = parsePostUrl("https://www.tiktok.com/@maya/video/7412345678901234567");
    expect(ownershipFromUrl(tt, "@Maya")).toBe(true);
    expect(ownershipFromUrl(tt, "someone_else")).toBe(false);
    expect(ownershipFromUrl(parsePostUrl("https://youtu.be/dQw4w9WgXcQ"), "maya")).toBeNull();
  });
});

describe("OAuth", () => {
  it("builds each platform's authorize URL with our state and redirect", () => {
    vi.stubEnv("INSTAGRAM_APP_ID", "ig-id"); vi.stubEnv("INSTAGRAM_APP_SECRET", "s");
    vi.stubEnv("TIKTOK_CLIENT_KEY", "tt-key"); vi.stubEnv("TIKTOK_CLIENT_SECRET", "s");
    vi.stubEnv("GOOGLE_CLIENT_ID", "g-id"); vi.stubEnv("GOOGLE_CLIENT_SECRET", "s");
    const ig = new URL(instagramProvider().authorizeUrl("st", "https://app.test/cb"));
    expect(ig.origin + ig.pathname).toBe("https://www.instagram.com/oauth/authorize");
    expect(ig.searchParams.get("scope")).toBe("instagram_business_basic,instagram_business_manage_insights");
    expect(ig.searchParams.get("state")).toBe("st");
    const tt = new URL(tiktokProvider().authorizeUrl("st", "https://app.test/cb"));
    expect(tt.searchParams.get("client_key")).toBe("tt-key");
    expect(tt.searchParams.get("scope")).toContain("video.list");
    const yt = new URL(youtubeProvider().authorizeUrl("st", "https://app.test/cb"));
    expect(yt.searchParams.get("access_type")).toBe("offline");
    expect(yt.searchParams.get("redirect_uri")).toBe("https://app.test/cb");
  });

  it("says which keys are missing", () => {
    expect(() => tiktokProvider().authorizeUrl("s", "r")).toThrow(/TIKTOK_CLIENT_KEY/);
  });

  it("exchanges an Instagram code for a long-lived token and reads the profile", async () => {
    vi.stubEnv("INSTAGRAM_APP_ID", "ig-id"); vi.stubEnv("INSTAGRAM_APP_SECRET", "secret");
    const calls: string[] = [];
    const f = vi.fn(async (url: string | URL | Request) => {
      const u = String(url);
      calls.push(u);
      if (u.startsWith("https://api.instagram.com/oauth/access_token")) return Response.json({ data: [{ access_token: "short", user_id: "17841", permissions: "instagram_business_basic" }] });
      if (u.startsWith("https://graph.instagram.com/access_token")) return Response.json({ access_token: "long", expires_in: 5183944 });
      if (u.startsWith("https://graph.instagram.com/me")) return Response.json({ user_id: "17841", username: "maya", account_type: "MEDIA_CREATOR", followers_count: 1234 });
      return new Response("nope", { status: 404 });
    }) as unknown as typeof fetch;
    const p = instagramProvider(f);
    const tokens = await p.exchangeCode("abc#_", "https://app.test/cb");
    expect(tokens.accessToken).toBe("long");
    expect(tokens.expiresAt!.getTime()).toBeGreaterThan(Date.now() + 59 * 86400_000);
    expect(calls[1]).toContain("grant_type=ig_exchange_token");
    expect(await p.profile("long")).toEqual({ platformAccountId: "17841", handle: "maya", isProfessional: true, followerCount: 1234 });
  });

  it("refreshes TikTok tokens with the refresh token", async () => {
    vi.stubEnv("TIKTOK_CLIENT_KEY", "k"); vi.stubEnv("TIKTOK_CLIENT_SECRET", "s");
    let body = "";
    const f = vi.fn(async (_: unknown, init?: RequestInit) => {
      body = String(init?.body);
      return Response.json({ access_token: "new", refresh_token: "r2", expires_in: 86400, scope: "user.info.basic,video.list" });
    }) as unknown as typeof fetch;
    const t = await tiktokProvider(f).refresh({ accessToken: "old", refreshToken: "r1" });
    expect(body).toContain("grant_type=refresh_token");
    expect(body).toContain("refresh_token=r1");
    expect(t).toMatchObject({ accessToken: "new", refreshToken: "r2", scopes: ["user.info.basic", "video.list"] });
  });

  it("mock mode is for local use only", async () => {
    vi.stubEnv("OAUTH_MODE", "mock");
    vi.stubEnv("NODE_ENV", "production");
    expect(() => oauthMode()).toThrow(/not allowed in production/);
    vi.stubEnv("NODE_ENV", "development");
    expect(oauthMode()).toBe("mock");
    const m = mockProvider("instagram");
    const t = await m.exchangeCode("maya_personal", "");
    expect(await m.profile(t.accessToken)).toMatchObject({ platformAccountId: "mock_instagram_maya_personal", isProfessional: false });
  });

  it("state must come back for the same platform", () => {
    const { state, cookie } = newState("tiktok");
    expect(checkState("tiktok", state, cookie)).toBe(true);
    expect(checkState("youtube", state, cookie)).toBe(false);
    expect(checkState("tiktok", state + "x", cookie)).toBe(false);
    expect(checkState("tiktok", state, undefined)).toBe(false);
  });
});

describe("rules", () => {
  const accounts = [{ id: "1", platform: "tiktok" as const, handle: "maya" }];
  it("only vetted creators with a fitting account can take a brief", () => {
    expect(eligibility({ tier: "unvetted", accounts }, { platforms: ["tiktok"], minTier: null }, false)).toMatch(/vetting/);
    expect(eligibility({ tier: "rejected", accounts }, { platforms: ["tiktok"], minTier: null }, false)).toMatch(/did not pass/);
    expect(eligibility({ tier: "c", accounts }, { platforms: ["tiktok"], minTier: "b" }, false)).toMatch(/tier B/);
    expect(eligibility({ tier: "a", accounts }, { platforms: ["youtube"], minTier: null }, false)).toMatch(/Connect a youtube/);
    expect(eligibility({ tier: "a", accounts }, { platforms: ["tiktok"], minTier: null }, true)).toMatch(/same|already/);
    expect(eligibility({ tier: "b", accounts }, { platforms: ["tiktok", "youtube"], minTier: "b" }, false)).toBeNull();
  });
  it("daily caps default to 3/2/2 and can be configured", () => {
    expect([dailyPostCap("instagram"), dailyPostCap("tiktok"), dailyPostCap("youtube")]).toEqual([3, 2, 2]);
    vi.stubEnv("POST_CAP_TIKTOK", "1");
    expect(dailyPostCap("tiktok")).toBe(1);
  });
  it("estimates CPM plus installs, capped", () => {
    expect(estimatePostCents(12_345, 2, 300, 150, null)).toBe(3703 + 300);
    expect(estimatePostCents(1_000_000, 0, 300, 0, 50_000)).toBe(50_000);
    expect(estimatePostCents(null, 0, 300, 0, null)).toBe(0);
  });
  it("validates the profile form", () => {
    expect(parseProfile({ displayName: " Maya ", niches: ["fitness", "nope", "fitness"], country: "us", minCpm: "$2.5" })).toEqual({
      displayName: "Maya", niches: ["fitness"], country: "US", minCpmCents: 250,
    });
    expect(() => parseProfile({ displayName: "" })).toThrow(/display name/);
    expect(() => parseProfile({ displayName: "M", country: "USA" })).toThrow(/two-letter/);
  });
});
