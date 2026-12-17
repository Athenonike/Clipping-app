import type { Platform } from "@clipping/contracts";

export interface ParsedPostUrl {
  platform: Platform;
  /** Shortcode (Instagram), video id (TikTok, YouTube). Stored as posts.platform_post_id. */
  postId: string;
  /** Handle in the URL, when the URL carries one (TikTok always; Instagram sometimes). */
  handle: string | null;
  /** Canonical URL we store. */
  url: string;
}

export class PostUrlError extends Error {}

const SHORT_LINK_HOSTS = new Set(["vm.tiktok.com", "vt.tiktok.com", "instagr.am"]);

/** Parse a public post URL. Throws PostUrlError with a message a creator can act on. */
export function parsePostUrl(input: string): ParsedPostUrl {
  let u: URL;
  try {
    u = new URL(input.trim());
  } catch {
    throw new PostUrlError("That isn't a link. Paste the full URL of your post.");
  }
  if (u.protocol !== "https:" && u.protocol !== "http:") throw new PostUrlError("Paste an https link to your post.");
  const host = u.hostname.toLowerCase().replace(/^(www\.|m\.)/, "");
  const parts = u.pathname.split("/").filter(Boolean);

  if (SHORT_LINK_HOSTS.has(host)) throw new PostUrlError("That's a short share link. Open it in a browser and paste the full address instead.");

  if (host === "instagram.com") {
    // /reel/{code}, /reels/{code}, /p/{code}, or /{handle}/reel/{code}
    const i = parts.findIndex((p) => p === "reel" || p === "reels" || p === "p");
    const code = i >= 0 ? parts[i + 1] : undefined;
    if (!code || !/^[A-Za-z0-9_-]{5,40}$/.test(code)) throw new PostUrlError("Paste the link to the Reel itself (instagram.com/reel/…).");
    const handle = i === 1 ? parts[0]!.toLowerCase() : null;
    return { platform: "instagram", postId: code, handle, url: `https://www.instagram.com/reel/${code}/` };
  }

  if (host === "tiktok.com") {
    // /@handle/video/{id}
    const m = u.pathname.match(/^\/@([A-Za-z0-9._]{1,40})\/video\/(\d{8,25})/);
    if (!m) throw new PostUrlError("Paste the link to the video itself (tiktok.com/@you/video/…).");
    const handle = m[1]!.toLowerCase();
    return { platform: "tiktok", postId: m[2]!, handle, url: `https://www.tiktok.com/@${handle}/video/${m[2]}` };
  }

  let ytId: string | null = null;
  if (host === "youtu.be") ytId = parts[0] ?? null;
  else if (host === "youtube.com") {
    if (parts[0] === "shorts") ytId = parts[1] ?? null;
    else if (parts[0] === "watch") ytId = u.searchParams.get("v");
  }
  if (host === "youtu.be" || host === "youtube.com") {
    if (!ytId || !/^[A-Za-z0-9_-]{11}$/.test(ytId)) throw new PostUrlError("Paste the link to the Short itself (youtube.com/shorts/…).");
    return { platform: "youtube", postId: ytId, handle: null, url: `https://www.youtube.com/shorts/${ytId}` };
  }

  throw new PostUrlError("We only track Instagram, TikTok and YouTube posts.");
}

/**
 * Does the URL belong to the connected account? true or false when the URL names a handle;
 * null when it can't tell from the URL (Instagram /reel/ links, YouTube). Those are confirmed
 * against the platform API by the review and metrics workstreams.
 */
export function ownershipFromUrl(parsed: ParsedPostUrl, accountHandle: string | null): boolean | null {
  if (!parsed.handle || !accountHandle) return null;
  return parsed.handle === accountHandle.toLowerCase().replace(/^@/, "");
}
