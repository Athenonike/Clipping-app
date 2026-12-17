import Link from "next/link";
import { redirect } from "next/navigation";
import { Shell } from "@/components/shell";
import { StatusPill } from "@/components/brand/ui";
import { requireRole } from "@/lib/auth";
import { formatCents } from "@/lib/brand/campaign-form";
import { getBrandContext, listCampaigns } from "@/lib/brand/campaigns";

export default async function BrandHome() {
  const user = await requireRole("brand");
  const ctx = await getBrandContext(user);
  if (!ctx) {
    return (
      <Shell user={user} title="Campaigns">
        <p className="card text-sm text-neutral-500">This account has no brand org. Sign up as a brand to run campaigns.</p>
      </Shell>
    );
  }
  if (!ctx.brand) redirect("/brand/onboarding");
  const campaigns = await listCampaigns(ctx.orgId);

  return (
    <Shell user={user} title={ctx.brand.name}>
      <div className="flex items-center justify-between">
        <h2 className="text-lg font-medium">Campaigns</h2>
        <div className="flex gap-3 text-sm">
          <Link href="/brand/onboarding" className="rounded-md border border-neutral-300 px-4 py-2 dark:border-neutral-700">Brand profile</Link>
          <Link href="/brand/campaigns/new" className="btn">New campaign</Link>
        </div>
      </div>
      {!campaigns.length ? (
        <section className="card flex flex-col gap-2">
          <h3 className="font-medium">Start your first campaign</h3>
          <p className="text-sm text-neutral-500">
            Set the budget and payout terms, upload a source video, fund it, then approve the briefs creators will film.
          </p>
          <Link href="/brand/campaigns/new" className="btn self-start">New campaign</Link>
        </section>
      ) : (
        <section className="card overflow-x-auto p-0">
          <table className="w-full text-sm">
            <thead className="text-left text-neutral-500">
              <tr>
                <th className="px-5 py-2">Campaign</th><th>Status</th><th className="text-right">Budget</th><th className="text-right">Funded</th>
                <th className="text-right">CPM</th><th className="px-5 text-right">Briefs to review</th>
              </tr>
            </thead>
            <tbody>
              {campaigns.map((c) => (
                <tr key={c.id} className="border-t border-neutral-100 dark:border-neutral-800">
                  <td className="px-5 py-2"><Link href={`/brand/campaigns/${c.id}`} className="font-medium underline-offset-2 hover:underline">{c.name}</Link></td>
                  <td><StatusPill status={c.status} /></td>
                  <td className="text-right tabular-nums">{formatCents(c.budget_cents, c.currency)}</td>
                  <td className="text-right tabular-nums">{formatCents(c.funded_cents, c.currency)}</td>
                  <td className="text-right tabular-nums">{formatCents(c.cpm_cents, c.currency)}</td>
                  <td className="px-5 text-right tabular-nums">
                    {c.brief_counts.draft ? <Link href={`/brand/campaigns/${c.id}/briefs`} className="underline">{c.brief_counts.draft}</Link> : "0"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}
    </Shell>
  );
}
