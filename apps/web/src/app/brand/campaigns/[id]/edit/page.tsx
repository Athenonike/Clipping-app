import { notFound, redirect } from "next/navigation";
import { Shell } from "@/components/shell";
import { CampaignForm } from "@/components/brand/campaign-form";
import { CampaignTabs } from "@/components/brand/ui";
import { HttpError, requireRole } from "@/lib/auth";
import { centsToInput } from "@/lib/brand/campaign-form";
import { getBrandContext, getCampaign } from "@/lib/brand/campaigns";
import { updateCampaignAction } from "../../../actions";

const day = (d: Date | null) => (d ? new Date(d).toISOString().slice(0, 10) : "");

export default async function EditCampaign({ params }: { params: Promise<{ id: string }> }) {
  const user = await requireRole("brand");
  const { id } = await params;
  const ctx = await getBrandContext(user);
  if (!ctx?.brand) redirect("/brand/onboarding");
  const c = await getCampaign(ctx.orgId, id).catch((e) => (e instanceof HttpError ? null : Promise.reject(e)));
  if (!c) notFound();
  if (c.status !== "draft") redirect(`/brand/campaigns/${id}`);
  const a = c.target_audience as { age_min?: number; age_max?: number; regions?: string[]; interests?: string[]; notes?: string };
  return (
    <Shell user={user} title={`Edit ${c.name}`}>
      <CampaignTabs id={id} current="edit" />
      <CampaignForm
        action={updateCampaignAction.bind(null, id)}
        submitLabel="Save changes"
        hasAppIds={Boolean(ctx.brand.ios_app_id || ctx.brand.android_package)}
        initial={{
          name: c.name, budget: centsToInput(c.budget_cents), cpm: centsToInput(c.cpm_cents),
          install_bonus: centsToInput(c.install_bonus_cents), trial_bonus: centsToInput(c.trial_bonus_cents),
          cap_per_post: centsToInput(c.cap_per_post_cents), platforms: c.platforms, destination_url: c.destination_url ?? "",
          mmp: c.mmp, starts_on: day(c.starts_at), ends_on: day(c.ends_at), age_min: a.age_min?.toString() ?? "",
          age_max: a.age_max?.toString() ?? "", regions: (a.regions ?? []).join(", "), interests: (a.interests ?? []).join(", "),
          audience_notes: a.notes ?? "",
        }}
      />
    </Shell>
  );
}
