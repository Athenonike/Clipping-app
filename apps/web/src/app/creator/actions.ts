"use server";

import { revalidatePath } from "next/cache";
import { redirect } from "next/navigation";
import { requireRole } from "@/lib/auth";
import { HttpError } from "@/lib/errors";
import { acceptBrief, withdrawAssignment } from "@/lib/creator/marketplace";
import { approvePost, submitPostUrl } from "@/lib/creator/posting";
import { parseProfile, saveProfile } from "@/lib/creator/profile";
import { disconnectAccount } from "@/lib/creator/social-accounts";

/** Run a creator action; turn a user-facing error into ?error= on `back`, and success into `next`. */
async function run(back: string, fn: () => Promise<string>): Promise<never> {
  let next: string;
  try {
    next = await fn();
  } catch (err) {
    if (err instanceof HttpError) redirect(`${back}${back.includes("?") ? "&" : "?"}error=${encodeURIComponent(err.message)}`);
    throw err;
  }
  revalidatePath("/creator", "layout");
  redirect(next);
}

const str = (f: FormData, k: string) => String(f.get(k) ?? "");

export async function saveProfileAction(form: FormData) {
  const user = await requireRole("creator");
  await run("/creator/profile", async () => {
    await saveProfile(user, parseProfile({ displayName: form.get("display_name"), niches: form.getAll("niches"), country: form.get("country"), minCpm: form.get("min_cpm") }));
    return "/creator/profile?saved=1";
  });
}

export async function disconnectAction(form: FormData) {
  const user = await requireRole("creator");
  await run("/creator/accounts", async () => {
    await disconnectAccount(user, str(form, "social_account_id"));
    return "/creator/accounts?disconnected=1";
  });
}

export async function acceptBriefAction(form: FormData) {
  const user = await requireRole("creator");
  await run("/creator/briefs", async () => {
    const { assignmentId } = await acceptBrief(user, str(form, "brief_id"), str(form, "social_account_id"));
    return `/creator/assignments/${assignmentId}`;
  });
}

export async function withdrawAction(form: FormData) {
  const user = await requireRole("creator");
  const id = str(form, "assignment_id");
  await run(`/creator/assignments/${id}`, async () => {
    await withdrawAssignment(user, id);
    return "/creator";
  });
}

export async function approvePostAction(form: FormData) {
  const user = await requireRole("creator");
  const id = str(form, "assignment_id");
  await run(`/creator/assignments/${id}`, async () => {
    await approvePost(user, id, { disclosure: form.get("confirm_disclosure") === "on", ownAccountOnly: form.get("confirm_account") === "on" });
    return `/creator/assignments/${id}?approved=1`;
  });
}

export async function submitPostUrlAction(form: FormData) {
  const user = await requireRole("creator");
  const id = str(form, "assignment_id");
  await run(`/creator/assignments/${id}`, async () => {
    await submitPostUrl(user, id, str(form, "url"));
    return `/creator/assignments/${id}?posted=1`;
  });
}
