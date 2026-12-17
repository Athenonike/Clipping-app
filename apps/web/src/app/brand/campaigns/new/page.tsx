import { redirect } from "next/navigation";
import { Shell } from "@/components/shell";
import { CampaignForm } from "@/components/brand/campaign-form";
import { requireRole } from "@/lib/auth";
import { getBrandContext } from "@/lib/brand/campaigns";
import { createCampaignAction } from "../../actions";

export default async function NewCampaign() {
  const user = await requireRole("brand");
  const ctx = await getBrandContext(user);
  if (!ctx?.brand) redirect("/brand/onboarding");
  return (
    <Shell user={user} title="New campaign">
      <CampaignForm
        action={createCampaignAction}
        submitLabel="Create draft"
        hasAppIds={Boolean(ctx.brand.ios_app_id || ctx.brand.android_package)}
        initial={{
          name: "", budget: "", cpm: "", install_bonus: "", trial_bonus: "", cap_per_post: "",
          platforms: ["instagram", "tiktok", "youtube"], destination_url: ctx.brand.website_url ?? "", mmp: "none",
          starts_on: "", ends_on: "", age_min: "", age_max: "", regions: "", interests: "", audience_notes: "",
        }}
      />
    </Shell>
  );
}
