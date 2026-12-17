// Parsing and validation for the brand-side forms (brand profile, campaign). Pure functions: no I/O,
// so they are unit tested and shared by server actions and route handlers.
import type { Platform } from "@clipping/contracts";

export const PLATFORMS: Platform[] = ["instagram", "tiktok", "youtube"];
export const MMP_PROVIDERS = ["none", "appsflyer", "adjust", "branch", "revenuecat"] as const;
export type MmpProvider = (typeof MMP_PROVIDERS)[number];

/** Smallest budget a campaign can be funded with. Below this, CPM payouts cannot cover a single creator. */
export const MIN_BUDGET_CENTS = 100_00;
export const MAX_BUDGET_CENTS = 1_000_000_00;

export class FormError extends Error {
  constructor(public readonly fields: Record<string, string>) {
    super(Object.entries(fields).map(([k, v]) => `${k}: ${v}`).join("; "));
    this.name = "FormError";
  }
}

export interface BrandProfileInput {
  name: string;
  website_url: string | null;
  app_category: string | null;
  ios_app_id: string | null;
  android_package: string | null;
}

export interface CampaignAudience {
  age_min?: number;
  age_max?: number;
  regions?: string[];
  interests?: string[];
  notes?: string;
}

export interface CampaignInput {
  name: string;
  budget_cents: number;
  cpm_cents: number;
  install_bonus_cents: number;
  trial_bonus_cents: number;
  cap_per_post_cents: number | null;
  platforms: Platform[];
  target_audience: CampaignAudience;
  destination_url: string | null;
  mmp: MmpProvider;
  starts_at: string | null;
  ends_at: string | null;
}

type Source = FormData | Record<string, unknown>;

function get(src: Source, key: string): string {
  const v = src instanceof FormData ? src.get(key) : src[key];
  if (v === null || v === undefined) return "";
  return typeof v === "string" ? v.trim() : String(v).trim();
}

function getAll(src: Source, key: string): string[] {
  if (src instanceof FormData) return src.getAll(key).map((v) => String(v).trim()).filter(Boolean);
  const v = src[key];
  if (Array.isArray(v)) return v.map((x) => String(x).trim()).filter(Boolean);
  return typeof v === "string" && v ? [v.trim()] : [];
}

const optional = (s: string) => (s === "" ? null : s);

/**
 * Dollars as typed ("1,250", "$0.75", "12.5") to integer cents. Returns null for an empty field and
 * NaN for anything that is not a non-negative amount with at most two decimals.
 */
export function parseMoneyToCents(raw: string): number | null {
  const s = raw.replace(/[$,\s]/g, "");
  if (s === "") return null;
  if (!/^\d+(\.\d{1,2})?$/.test(s)) return Number.NaN;
  const [whole, frac = ""] = s.split(".");
  return Number(whole) * 100 + Number(frac.padEnd(2, "0"));
}

export function formatCents(cents: number | string | null | undefined, currency = "USD"): string {
  if (cents === null || cents === undefined || cents === "") return "–";
  return new Intl.NumberFormat("en-US", { style: "currency", currency }).format(Number(cents) / 100);
}

/** Cents back to the plain dollar string a form field shows ("1250.5" → "1250.50"). */
export const centsToInput = (cents: number | string | null | undefined) =>
  cents === null || cents === undefined ? "" : (Number(cents) / 100).toFixed(2);

function isHttpUrl(s: string): boolean {
  try {
    const u = new URL(s);
    return u.protocol === "https:" || u.protocol === "http:";
  } catch {
    return false;
  }
}

/** "us, gb ,  CA" → ["US","GB","CA"]; free-text lists are split on commas or new lines. */
const splitList = (s: string, upper = false) =>
  s.split(/[,\n]/).map((x) => (upper ? x.trim().toUpperCase() : x.trim())).filter(Boolean);

export function parseBrandProfile(src: Source): BrandProfileInput {
  const errors: Record<string, string> = {};
  const name = get(src, "name");
  if (!name) errors.name = "required";
  else if (name.length > 200) errors.name = "200 characters at most";

  const website = optional(get(src, "website_url"));
  if (website && !isHttpUrl(website)) errors.website_url = "must be an http(s) URL";

  const ios = optional(get(src, "ios_app_id"));
  // App Store ids are numeric ("1234567890"), sometimes typed with the "id" prefix.
  const iosId = ios ? ios.replace(/^id/i, "") : null;
  if (iosId && !/^\d{6,12}$/.test(iosId)) errors.ios_app_id = "the numeric App Store id, e.g. 1234567890";

  const android = optional(get(src, "android_package"));
  if (android && !/^[a-zA-Z][\w]*(\.[a-zA-Z][\w]*)+$/.test(android)) errors.android_package = "a package name like com.example.app";

  if (Object.keys(errors).length) throw new FormError(errors);
  return { name, website_url: website, app_category: optional(get(src, "app_category")), ios_app_id: iosId, android_package: android };
}

/** Parse the campaign form. `hasAppIds` says whether the brand profile carries an App Store or Play id. */
export function parseCampaignForm(src: Source, opts: { hasAppIds: boolean }): CampaignInput {
  const errors: Record<string, string> = {};
  const money = (key: string, { required = false, min = 0 } = {}): number | null => {
    const c = parseMoneyToCents(get(src, key));
    if (c === null) {
      if (required) errors[key] = "required";
      return null;
    }
    if (Number.isNaN(c)) {
      errors[key] = "a dollar amount like 12.50";
      return null;
    }
    if (c < min) errors[key] = `at least ${formatCents(min)}`;
    return c;
  };

  const name = get(src, "name");
  if (!name) errors.name = "required";
  else if (name.length > 200) errors.name = "200 characters at most";

  const budget = money("budget", { required: true, min: MIN_BUDGET_CENTS });
  if (budget !== null && budget > MAX_BUDGET_CENTS) errors.budget = `at most ${formatCents(MAX_BUDGET_CENTS)}`;
  const cpm = money("cpm", { required: true, min: 1 });
  const install = money("install_bonus") ?? 0;
  const trial = money("trial_bonus") ?? 0;
  const cap = money("cap_per_post");
  if (cap !== null && cap === 0) errors.cap_per_post = "leave empty for no cap";
  if (cap !== null && budget !== null && cap > budget) errors.cap_per_post = "cannot exceed the budget";

  const platforms = getAll(src, "platforms") as Platform[];
  if (!platforms.length) errors.platforms = "pick at least one";
  else if (platforms.some((p) => !PLATFORMS.includes(p))) errors.platforms = "unknown platform";

  const mmp = (get(src, "mmp") || "none") as MmpProvider;
  if (!MMP_PROVIDERS.includes(mmp)) errors.mmp = "unknown provider";

  const destination = optional(get(src, "destination_url"));
  if (destination && !isHttpUrl(destination)) errors.destination_url = "must be an http(s) URL";
  if (!destination && !opts.hasAppIds) errors.destination_url = "add a destination URL, or app ids on the brand profile";

  const audience: CampaignAudience = {};
  const ageMin = get(src, "age_min");
  const ageMax = get(src, "age_max");
  for (const [key, raw] of [["age_min", ageMin], ["age_max", ageMax]] as const) {
    if (!raw) continue;
    const n = Number(raw);
    if (!Number.isInteger(n) || n < 13 || n > 100) errors[key] = "a whole age from 13 to 100";
    else audience[key] = n;
  }
  if (audience.age_min && audience.age_max && audience.age_min > audience.age_max) errors.age_max = "must be at least the minimum age";
  const regions = splitList(get(src, "regions"), true);
  if (regions.some((r) => !/^[A-Z]{2}$/.test(r))) errors.regions = "two-letter country codes, e.g. US, GB";
  else if (regions.length) audience.regions = regions;
  const interests = splitList(get(src, "interests"));
  if (interests.length) audience.interests = interests.slice(0, 20);
  const notes = get(src, "audience_notes");
  if (notes) audience.notes = notes.slice(0, 2000);

  const date = (key: string): string | null => {
    const raw = get(src, key);
    if (!raw) return null;
    // <input type="date"> sends YYYY-MM-DD; store as midnight UTC.
    if (!/^\d{4}-\d{2}-\d{2}$/.test(raw) || Number.isNaN(Date.parse(`${raw}T00:00:00Z`))) {
      errors[key] = "a date";
      return null;
    }
    return `${raw}T00:00:00.000Z`;
  };
  const starts = date("starts_on");
  const ends = date("ends_on");
  if (starts && ends && ends <= starts) errors.ends_on = "must be after the start date";

  if (Object.keys(errors).length) throw new FormError(errors);
  return {
    name,
    budget_cents: budget!,
    cpm_cents: cpm!,
    install_bonus_cents: install,
    trial_bonus_cents: trial,
    cap_per_post_cents: cap,
    platforms: [...new Set(platforms)],
    target_audience: audience,
    destination_url: destination,
    mmp,
    starts_at: starts,
    ends_at: ends,
  };
}
