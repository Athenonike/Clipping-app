import "server-only";
import { getPool } from "../db";
import { HttpError } from "../errors";
import type { SessionUser } from "../auth";
import { NICHES } from "./config";
import { requireCreator } from "./social-accounts";

export interface ProfileInput {
  displayName: string;
  niches: string[];
  country: string | null;
  minCpmCents: number | null;
}

/** Validate and normalise the onboarding form. Pure, so it is unit-tested. */
export function parseProfile(form: { displayName?: unknown; niches?: unknown; country?: unknown; minCpm?: unknown }): ProfileInput {
  const displayName = String(form.displayName ?? "").trim().slice(0, 60);
  if (!displayName) throw new HttpError(400, "Add a display name.");
  const niches = (Array.isArray(form.niches) ? form.niches : [form.niches]).map(String).filter((n) => (NICHES as readonly string[]).includes(n));
  if (niches.length > 5) throw new HttpError(400, "Pick up to 5 niches.");
  const countryRaw = String(form.country ?? "").trim().toUpperCase();
  if (countryRaw && !/^[A-Z]{2}$/.test(countryRaw)) throw new HttpError(400, "Use a two-letter country code, like US.");
  const cpmRaw = String(form.minCpm ?? "").trim().replace(/^\$/, "");
  let minCpmCents: number | null = null;
  if (cpmRaw) {
    const v = Number(cpmRaw);
    if (!Number.isFinite(v) || v < 0 || v > 1000) throw new HttpError(400, "Enter your minimum rate per 1,000 views in dollars, like 2.50.");
    minCpmCents = Math.round(v * 100);
  }
  return { displayName, niches: [...new Set(niches)], country: countryRaw || null, minCpmCents };
}

export async function saveProfile(user: SessionUser, input: ProfileInput): Promise<void> {
  const creatorId = requireCreator(user);
  await getPool().query(
    "update public.creators set display_name = $2, niches = $3, country = $4, min_cpm_cents = $5 where id = $1",
    [creatorId, input.displayName, input.niches, input.country, input.minCpmCents],
  );
}
