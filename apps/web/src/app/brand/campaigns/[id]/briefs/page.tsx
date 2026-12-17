import { notFound, redirect } from "next/navigation";
import { Shell } from "@/components/shell";
import { CampaignTabs } from "@/components/brand/ui";
import { HttpError, requireRole } from "@/lib/auth";
import { listBriefs } from "@/lib/brand/briefs";
import { getBrandContext, getCampaign } from "@/lib/brand/campaigns";
import { BriefReview } from "./review";

export default async function BriefsPage({ params }: { params: Promise<{ id: string }> }) {
  const user = await requireRole("brand");
  const { id } = await params;
  const ctx = await getBrandContext(user);
  if (!ctx?.brand) redirect("/brand/onboarding");
  const c = await getCampaign(ctx.orgId, id).catch((e) => (e instanceof HttpError ? null : Promise.reject(e)));
  if (!c) notFound();
  const briefs = await listBriefs(ctx.orgId, id);
  return (
    <Shell user={user} title={c.name}>
      <CampaignTabs id={id} current="briefs" />
      {!briefs.length ? (
        <p className="card text-sm text-neutral-500">
          No briefs yet. Upload a source video on the overview tab; briefs appear here once it has been processed.
        </p>
      ) : (
        <BriefReview
          campaignId={id}
          campaignStatus={c.status}
          briefs={briefs.map((b) => ({ ...b, approved_at: b.approved_at?.toISOString() ?? null, updated_at: b.updated_at.toISOString() }))}
        />
      )}
    </Shell>
  );
}
