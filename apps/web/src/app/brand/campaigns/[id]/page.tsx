import Link from "next/link";
import { notFound, redirect } from "next/navigation";
import { Shell } from "@/components/shell";
import { ActionButton } from "@/components/brand/action-button";
import { CampaignTabs, StatusPill } from "@/components/brand/ui";
import { UploadForm } from "@/components/brand/upload-form";
import { HttpError, requireRole } from "@/lib/auth";
import { formatCents } from "@/lib/brand/campaign-form";
import { getBrandContext, getCampaign, listSourceVideos } from "@/lib/brand/campaigns";
import { confirmCheckoutReturn, devBypassEnabled } from "@/lib/brand/payments";
import { getPool } from "@/lib/db";
import { campaignStatusAction, fundCampaignAction, requestBriefsAction } from "../../actions";

const PLATFORM = { instagram: "Instagram", tiktok: "TikTok", youtube: "YouTube" } as Record<string, string>;
const fmtDate = (d: Date | null) => (d ? new Date(d).toLocaleDateString("en-US", { dateStyle: "medium", timeZone: "UTC" }) : null);

export default async function CampaignOverview({
  params,
  searchParams,
}: {
  params: Promise<{ id: string }>;
  searchParams: Promise<Record<string, string | undefined>>;
}) {
  const user = await requireRole("brand");
  const { id } = await params;
  const sp = await searchParams;
  const ctx = await getBrandContext(user);
  if (!ctx?.brand) redirect("/brand/onboarding");

  // Back from Stripe Checkout: confirm with Stripe (the webhook may not have arrived yet).
  let notice: string | null = null;
  if (sp.checkout_session) {
    const r = await confirmCheckoutReturn(user, id, sp.checkout_session).catch(() => "error" as const);
    notice = r === "funded" || r === "already_paid" ? "Payment received. Your campaign is funded." : r === "not_paid" ? "Payment is still processing. This page updates when it clears." : "We could not confirm that payment. If you were charged, contact us.";
  } else if (sp.funded) notice = "Payment received. Your campaign is funded.";
  else if (sp.checkout === "cancelled") notice = "Checkout cancelled. Nothing was charged.";

  const c = await getCampaign(ctx.orgId, id).catch((e) => (e instanceof HttpError ? null : Promise.reject(e)));
  if (!c) notFound();
  const [videos, counts] = await Promise.all([
    listSourceVideos(ctx.orgId, id),
    getPool().query<{ status: string; n: number }>("select status, count(*)::int as n from public.briefs where org_id = $1 and campaign_id = $2 group by status", [ctx.orgId, id]),
  ]);
  const briefs = Object.fromEntries(counts.rows.map((r) => [r.status, r.n])) as Record<string, number>;
  const audience = c.target_audience as { age_min?: number; age_max?: number; regions?: string[]; interests?: string[] };
  const closed = c.status === "completed" || c.status === "cancelled";

  const terms: [string, string][] = [
    ["Budget", formatCents(c.budget_cents, c.currency)],
    ["CPM", formatCents(c.cpm_cents, c.currency)],
    ["Bonus per install", formatCents(c.install_bonus_cents, c.currency)],
    ["Bonus per trial", formatCents(c.trial_bonus_cents, c.currency)],
    ["Cap per post", c.cap_per_post_cents === null ? "No cap" : formatCents(c.cap_per_post_cents, c.currency)],
    ["Platforms", c.platforms.map((p) => PLATFORM[p] ?? p).join(", ")],
    ["Dates", [fmtDate(c.starts_at), fmtDate(c.ends_at)].filter(Boolean).join(" to ") || "Not set"],
    ["Audience", [audience.age_min || audience.age_max ? `ages ${audience.age_min ?? 13} to ${audience.age_max ?? "any"}` : null, audience.regions?.join(", "), audience.interests?.join(", ")].filter(Boolean).join("; ") || "Not set"],
    ["Destination", c.destination_url ?? "App store ids from the brand profile"],
    ["Attribution", c.mmp === "none" ? "None yet" : c.mmp],
  ];

  return (
    <Shell user={user} title={c.name}>
      <CampaignTabs id={id} current="overview" />
      {notice && <p role="status" className="card border-blue-200 text-sm">{notice}</p>}

      <section className="card flex flex-wrap items-center gap-4">
        <div className="flex items-center gap-2"><span className="text-sm text-neutral-500">Status</span> <StatusPill status={c.status} /></div>
        <div className="ml-auto flex flex-wrap items-start gap-3">
          {c.status === "draft" && (
            <>
              <Link href={`/brand/campaigns/${id}/edit`} className="rounded-md border border-neutral-300 px-4 py-2 dark:border-neutral-700">Edit</Link>
              <ActionButton action={campaignStatusAction.bind(null, id, "cancel")} label="Cancel" variant="secondary" confirm="Cancel this draft campaign?" />
              <ActionButton
                action={fundCampaignAction.bind(null, id)}
                label={`Fund ${formatCents(c.budget_cents, c.currency)}`}
                pendingLabel="Opening checkout…"
              />
            </>
          )}
          {c.status === "funded" && (
            <ActionButton
              action={campaignStatusAction.bind(null, id, "launch")}
              label="Launch"
              confirm={`Launch now? ${briefs.approved ?? 0} approved briefs become visible to creators.`}
            />
          )}
          {c.status === "active" && <ActionButton action={campaignStatusAction.bind(null, id, "pause")} label="Pause" variant="secondary" />}
          {c.status === "paused" && <ActionButton action={campaignStatusAction.bind(null, id, "resume")} label="Resume" />}
        </div>
        {c.status === "draft" && devBypassEnabled() && (
          <p className="w-full text-xs text-amber-700">Dev mode: payments are simulated (PAYMENTS_DEV_BYPASS=1, no Stripe key).</p>
        )}
        <p className="w-full text-sm text-neutral-500">
          {c.status === "draft" && "Edit the terms, upload a source video and fund the budget. Terms lock once funded."}
          {c.status === "funded" && "Funded. Approve the briefs you like, then launch to show them to creators."}
          {c.status === "active" && "Live. Approved briefs are open to creators; new approvals go live straight away."}
          {c.status === "paused" && "Paused. Creators cannot take new briefs; posts already made keep being tracked."}
        </p>
      </section>

      <div className="grid gap-6 md:grid-cols-2">
        <section className="card">
          <h2 className="mb-3 font-medium">Terms</h2>
          <dl className="grid grid-cols-[auto_1fr] gap-x-6 gap-y-1 text-sm">
            {terms.map(([k, v]) => (
              <div key={k} className="contents"><dt className="text-neutral-500">{k}</dt><dd className="break-words">{v}</dd></div>
            ))}
          </dl>
        </section>
        <section className="card flex flex-col gap-3">
          <h2 className="font-medium">Briefs</h2>
          <dl className="grid grid-cols-2 gap-2 text-sm">
            {(["draft", "approved", "open", "rejected"] as const).map((s) => (
              <div key={s} className="flex items-center justify-between rounded-md bg-neutral-50 px-3 py-2 dark:bg-neutral-800">
                <dt className="text-neutral-500">{s === "draft" ? "To review" : s === "open" ? "Live" : s[0]!.toUpperCase() + s.slice(1)}</dt>
                <dd className="font-semibold tabular-nums">{briefs[s] ?? 0}</dd>
              </div>
            ))}
          </dl>
          <Link href={`/brand/campaigns/${id}/briefs`} className="btn self-start">Review briefs</Link>
        </section>
      </div>

      <section className="card flex flex-col gap-3">
        <h2 className="font-medium">Source videos</h2>
        <p className="text-sm text-neutral-500">Upload a demo, podcast or founder video. We cut it into moments and write 30 to 50 distinct briefs from it.</p>
        <UploadForm campaignId={id} disabled={closed} />
        {videos.length > 0 && (
          <table className="w-full text-sm">
            <thead className="text-left text-neutral-500">
              <tr><th className="py-1">File</th><th>Status</th><th className="text-right">Length</th><th className="text-right">Moments</th><th className="pl-4">Briefs</th></tr>
            </thead>
            <tbody>
              {videos.map((v) => (
                <tr key={v.id} className="border-t border-neutral-100 align-top dark:border-neutral-800">
                  <td className="py-2">{v.original_filename}</td>
                  <td><StatusPill status={v.status} />{v.error && <div className="text-xs text-red-600">{v.error}</div>}</td>
                  <td className="text-right tabular-nums">{v.duration_s ? `${Math.round(Number(v.duration_s))} s` : "–"}</td>
                  <td className="text-right tabular-nums">{v.moment_count}</td>
                  <td className="pl-4">
                    {v.batch_status ? (
                      <span className="text-neutral-500">{v.batch_status === "succeeded" ? `${v.batch_selected ?? 0} written` : v.batch_status}</span>
                    ) : v.status === "ready" && !closed ? (
                      <ActionButton action={requestBriefsAction.bind(null, id, v.id)} label="Write briefs" variant="secondary" pendingLabel="Queuing…" />
                    ) : (
                      <span className="text-neutral-500">after processing</span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
    </Shell>
  );
}
