"use server";

import { revalidatePath } from "next/cache";
import { redirect } from "next/navigation";
import { HttpError, requireRole } from "@/lib/auth";
import { decideBriefs, editBrief, type BriefDecision } from "@/lib/brand/briefs";
import { FormError, parseBrandProfile, parseCampaignForm } from "@/lib/brand/campaign-form";
import {
  changeCampaignStatus,
  createCampaign,
  getBrandContext,
  requestBriefs,
  saveBrandProfile,
  updateCampaign,
  type CampaignAction,
} from "@/lib/brand/campaigns";
import { startCheckout } from "@/lib/brand/payments";

export type FormState = { error?: string; fields?: Record<string, string>; ok?: string } | undefined;

function toState(err: unknown): FormState {
  if (err instanceof FormError) return { error: "Check the highlighted fields.", fields: err.fields };
  if (err instanceof HttpError) return { error: err.message };
  if (err && typeof err === "object" && "name" in err && err.name === "ContractError") return { error: (err as Error).message };
  console.error(err);
  return { error: "Something went wrong. Try again." };
}

export async function saveBrandProfileAction(_: FormState, form: FormData): Promise<FormState> {
  const user = await requireRole("brand");
  try {
    await saveBrandProfile(user, parseBrandProfile(form));
  } catch (err) {
    return toState(err);
  }
  revalidatePath("/brand");
  redirect(String(form.get("next") || "/brand"));
}

async function hasAppIds(user: Awaited<ReturnType<typeof requireRole>>) {
  const ctx = await getBrandContext(user);
  return Boolean(ctx?.brand?.ios_app_id || ctx?.brand?.android_package);
}

export async function createCampaignAction(_: FormState, form: FormData): Promise<FormState> {
  const user = await requireRole("brand");
  let id: string;
  try {
    id = await createCampaign(user, parseCampaignForm(form, { hasAppIds: await hasAppIds(user) }));
  } catch (err) {
    return toState(err);
  }
  redirect(`/brand/campaigns/${id}`);
}

export async function updateCampaignAction(campaignId: string, _: FormState, form: FormData): Promise<FormState> {
  const user = await requireRole("brand");
  try {
    await updateCampaign(user, campaignId, parseCampaignForm(form, { hasAppIds: await hasAppIds(user) }));
  } catch (err) {
    return toState(err);
  }
  redirect(`/brand/campaigns/${campaignId}`);
}

export async function campaignStatusAction(campaignId: string, action: CampaignAction): Promise<FormState> {
  const user = await requireRole("brand");
  try {
    await changeCampaignStatus(user, campaignId, action);
  } catch (err) {
    return toState(err);
  }
  revalidatePath(`/brand/campaigns/${campaignId}`, "layout");
  return { ok: `Campaign ${action === "cancel" ? "cancelled" : action === "launch" ? "launched" : action + "d"}.` };
}

export async function fundCampaignAction(campaignId: string): Promise<FormState> {
  const user = await requireRole("brand");
  let url: string;
  try {
    url = (await startCheckout(user, campaignId)).url;
  } catch (err) {
    return toState(err);
  }
  redirect(url);
}

export async function requestBriefsAction(campaignId: string, sourceVideoId: string): Promise<FormState> {
  const user = await requireRole("brand");
  try {
    await requestBriefs(user, campaignId, sourceVideoId);
  } catch (err) {
    return toState(err);
  }
  revalidatePath(`/brand/campaigns/${campaignId}`);
  return { ok: "Brief generation queued." };
}

export async function decideBriefsAction(campaignId: string, decision: BriefDecision, briefIds: string[]): Promise<FormState> {
  const user = await requireRole("brand");
  try {
    const n = await decideBriefs(user, campaignId, briefIds, decision);
    revalidatePath(`/brand/campaigns/${campaignId}`, "layout");
    return { ok: `${n} brief${n === 1 ? "" : "s"} ${decision === "approve" ? "approved" : "rejected"}.` };
  } catch (err) {
    return toState(err);
  }
}

export async function editBriefAction(campaignId: string, briefId: string, _: FormState, form: FormData): Promise<FormState> {
  const user = await requireRole("brand");
  try {
    await editBrief(user, campaignId, briefId, form);
  } catch (err) {
    return toState(err);
  }
  revalidatePath(`/brand/campaigns/${campaignId}/briefs`);
  return { ok: "Saved." };
}
