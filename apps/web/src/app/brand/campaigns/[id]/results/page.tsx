import { notFound, redirect } from "next/navigation";
import { Shell } from "@/components/shell";
import { CampaignTabs, Stat } from "@/components/brand/ui";
import { ViewsSparkline } from "@/components/brand/views-sparkline";
import { HttpError, requireRole } from "@/lib/auth";
import { formatCents } from "@/lib/brand/campaign-form";
import { getBrandContext, getCampaign } from "@/lib/brand/campaigns";
import { getCampaignResults } from "@/lib/brand/results";
import { byCreator, byHookType, fmtInt, fmtRate, totals, type Rollup } from "@/lib/brand/results-summary";

const PLATFORM = { instagram: "Instagram", tiktok: "TikTok", youtube: "YouTube" } as Record<string, string>;

function RollupTable({ title, first, rows, currency }: { title: string; first: string; rows: Rollup[]; currency: string }) {
  return (
    <section className="card overflow-x-auto">
      <h2 className="mb-3 font-medium">{title}</h2>
      <table className="w-full text-sm">
        <thead className="text-left text-neutral-500">
          <tr>
            <th className="py-1">{first}</th><th className="text-right">Posts</th><th className="text-right">Views</th><th className="text-right">Clicks</th>
            <th className="text-right">Installs</th><th className="text-right">Installs / 1k views</th><th className="text-right">Earned</th><th className="text-right">Cost / install</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.key} className="border-t border-neutral-100 tabular-nums dark:border-neutral-800">
              <td className="py-1.5 capitalize">{r.label}</td>
              <td className="text-right">{r.posts}</td><td className="text-right">{fmtInt(r.views)}</td><td className="text-right">{fmtInt(r.clicks)}</td>
              <td className="text-right">{fmtInt(r.installs)}</td><td className="text-right">{fmtRate(r.installs_per_1k)}</td>
              <td className="text-right">{formatCents(r.earned_cents, currency)}</td>
              <td className="text-right">{r.cost_per_install_cents === null ? "–" : formatCents(r.cost_per_install_cents, currency)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}

export default async function ResultsPage({ params }: { params: Promise<{ id: string }> }) {
  const user = await requireRole("brand");
  const { id } = await params;
  const ctx = await getBrandContext(user);
  if (!ctx?.brand) redirect("/brand/onboarding");
  const c = await getCampaign(ctx.orgId, id).catch((e) => (e instanceof HttpError ? null : Promise.reject(e)));
  if (!c) notFound();
  const r = await getCampaignResults(ctx.orgId, id);
  const t = totals(r.posts, r.unattributed);
  const remaining = r.funded_cents - r.earned_cents;

  return (
    <Shell user={user} title={c.name}>
      <CampaignTabs id={id} current="results" />
      <div className="grid grid-cols-2 gap-3 md:grid-cols-5">
        <Stat label="Posts" value={fmtInt(r.posts.length)} />
        <Stat label="Views" value={fmtInt(t.views)} sub="latest count per post" />
        <Stat label="Installs" value={fmtInt(t.installs)} sub={`${fmtInt(t.trials)} trials · ${fmtInt(t.clicks)} clicks`} />
        <Stat label="Creator earnings" value={formatCents(r.earned_cents, c.currency)} sub={t.cost_per_install_cents === null ? undefined : `${formatCents(t.cost_per_install_cents, c.currency)} per install`} />
        <Stat label="Budget left" value={formatCents(remaining, c.currency)} sub={`of ${formatCents(r.funded_cents, c.currency)} funded`} />
      </div>

      {r.posts.length === 0 ? (
        <p className="card text-sm text-neutral-500">
          No posts yet. Once creators post from approved briefs, views are pulled at 1 hour, 6 hours, 1 day, 3 days and 7 days, and installs arrive from your attribution provider.
        </p>
      ) : (
        <>
          <section className="card overflow-x-auto">
            <h2 className="mb-3 font-medium">By post</h2>
            <table className="w-full text-sm">
              <thead className="text-left text-neutral-500">
                <tr>
                  <th className="py-1">Post</th><th>Creator</th><th>Hook</th><th>Views over time</th><th className="text-right">Views</th>
                  <th className="text-right">Clicks</th><th className="text-right">Installs</th><th className="text-right">Trials</th><th className="text-right">Earned</th>
                </tr>
              </thead>
              <tbody>
                {r.posts.map((p) => (
                  <tr key={p.post_id} className="border-t border-neutral-100 align-middle tabular-nums dark:border-neutral-800">
                    <td className="py-1.5">
                      {p.url ? <a href={p.url} target="_blank" rel="noreferrer" className="underline">{PLATFORM[p.platform] ?? p.platform}</a> : PLATFORM[p.platform] ?? p.platform}
                      {p.posted_at && <div className="text-xs text-neutral-500">{new Date(p.posted_at).toLocaleDateString()}</div>}
                    </td>
                    <td>{p.creator_name}{p.handle && <div className="text-xs text-neutral-500">@{p.handle}</div>}</td>
                    <td className="max-w-56"><div className="truncate" title={p.hook_line ?? ""}>{p.hook_line ?? "–"}</div><div className="text-xs capitalize text-neutral-500">{p.hook_type?.replace(/_/g, " ")}</div></td>
                    <td><ViewsSparkline points={r.curves[p.post_id] ?? []} /></td>
                    <td className="text-right">{fmtInt(p.views)}</td><td className="text-right">{fmtInt(p.clicks)}</td>
                    <td className="text-right">{fmtInt(p.installs)}</td><td className="text-right">{fmtInt(p.trials)}</td>
                    <td className="text-right">{formatCents(p.earned_cents, c.currency)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            {(r.unattributed.installs > 0 || r.unattributed.clicks > 0) && (
              <p className="mt-3 text-xs text-neutral-500">
                Plus {fmtInt(r.unattributed.installs)} installs and {fmtInt(r.unattributed.clicks)} clicks we could not tie to a single post; they count in the totals above.
              </p>
            )}
          </section>
          <RollupTable title="By creator" first="Creator" rows={byCreator(r.posts)} currency={c.currency} />
          <RollupTable title="By hook type" first="Hook type" rows={byHookType(r.posts)} currency={c.currency} />
        </>
      )}
    </Shell>
  );
}
