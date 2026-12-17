"use server";

import { revalidatePath } from "next/cache";
import { redirect } from "next/navigation";
import { requireRole } from "@/lib/auth";
import { HttpError } from "@/lib/errors";
import type { CreatorTier } from "@/lib/creator/config";
import { overrideVetting } from "@/lib/creator/vetting";

export async function overrideVettingAction(form: FormData) {
  const admin = await requireRole("admin");
  try {
    await overrideVetting(admin, String(form.get("social_account_id")), String(form.get("tier")) as CreatorTier, String(form.get("reason") ?? ""));
  } catch (err) {
    if (err instanceof HttpError) redirect(`/admin/creators?error=${encodeURIComponent(err.message)}`);
    throw err;
  }
  revalidatePath("/admin/creators");
  redirect("/admin/creators?saved=1");
}
