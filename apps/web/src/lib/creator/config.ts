import type { Platform } from "@clipping/contracts";

/** Workstream 5 settings. Values are starting points from the build plan, kept here so they change in one place. */

export const PLATFORMS: Platform[] = ["instagram", "tiktok", "youtube"];

export const PLATFORM_LABEL: Record<Platform, string> = { instagram: "Instagram", tiktok: "TikTok", youtube: "YouTube" };

/**
 * Per-account daily caps on approved posts. Well under each platform's own limit, because many
 * sponsored posts a day hurts a creator's reach. Override with POST_CAP_INSTAGRAM etc.
 */
export function dailyPostCap(platform: Platform): number {
  const defaults: Record<Platform, number> = { instagram: 3, tiktok: 2, youtube: 2 };
  const raw = process.env[`POST_CAP_${platform.toUpperCase()}`];
  const n = raw ? Number(raw) : NaN;
  return Number.isInteger(n) && n >= 0 ? n : defaults[platform];
}

/** Hours a creator has to upload their cut after accepting a brief. */
export const ASSIGNMENT_DUE_HOURS = 72;

/** Tiers allowed to pick up work. */
export const WORKING_TIERS = ["a", "b", "c"] as const;
export type CreatorTier = "unvetted" | "a" | "b" | "c" | "rejected";
export const TIER_RANK: Record<CreatorTier, number> = { a: 3, b: 2, c: 1, unvetted: 0, rejected: -1 };

export const NICHES = [
  "productivity", "finance", "fitness", "health", "education", "gaming", "beauty", "fashion", "food",
  "travel", "tech", "dating", "parenting", "music", "comedy", "lifestyle", "business", "ai",
] as const;
