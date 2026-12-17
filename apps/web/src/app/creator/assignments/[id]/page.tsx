import { notFound } from "next/navigation";
import { Flash } from "@/components/flash";
import { Shell } from "@/components/shell";
import { HttpError, requireRole } from "@/lib/auth";
import { dailyPostCap, PLATFORM_LABEL } from "@/lib/creator/config";
import { money } from "@/lib/creator/earnings";
import { nextStep } from "@/lib/creator/home";
import { getAssignment, type AssignmentDetail } from "@/lib/creator/posting";
import { presignGet } from "@/lib/storage";
import { approvePostAction, submitPostUrlAction, withdrawAction } from "../../actions";
import { CutUpload } from "./cut-upload";

async function signed(key: string | null | undefined): Promise<string | null> {
  if (!key) return null;
  try {
    return await presignGet(key, 3600);
  } catch {
    return null; // storage not configured locally
  }
}

export default async function AssignmentPage({ params, searchParams }: { params: Promise<{ id: string }>; searchParams: Promise<{ error?: string; approved?: string; posted?: string }> }) {
  const user = await requireRole("creator");
  const { id } = await params;
  const q = await searchParams;
  let a: AssignmentDetail;
  try {
    a = await getAssignment(user, id);
  } catch (err) {
    if (err instanceof HttpError && err.status === 404) notFound();
    throw err;
  }
  const c = a.brief.content;
  const [sourceUrl, cutUrl] = await Promise.all([signed(a.brief.sourceR2Key), signed(a.submission?.r2Key)]);
  const where = a.account ? `${PLATFORM_LABEL[a.account.platform]} @${a.account.handle ?? "?"}` : "your account";
  const canUpload = ["accepted", "cut_submitted"].includes(a.status) && !["checking", "needs_review", "approved"].includes(a.submission?.status ?? "");

  return (
    <Shell user={user} title={`“${c.hook_line}”`}>
      <Flash error={q.error} success={q.posted ? "Link saved. We'll start tracking views within the hour." : q.approved ? "Approved. Post it now, then paste the link below." : null} />
      <p className="text-sm text-neutral-500">
        {a.campaign.brandName} · {a.campaign.name} · {where} · <strong>{nextStep(a.status, a.submission?.status ?? null)}</strong>
      </p>

      <section className="card flex flex-col gap-3 text-sm">
        <h2 className="font-medium">The brief</h2>
        <p><span className="text-neutral-500">Format:</span> {c.format.replace(/_/g, " ")}{c.target_length_s ? `, about ${c.target_length_s} seconds` : ""}</p>
        <ol className="list-decimal pl-5">{c.shots.map((s, i) => <li key={i}>{s.description}{s.duration_s ? ` (${s.duration_s}s)` : ""}</li>)}</ol>
        {c.on_screen_text?.length ? <p><span className="text-neutral-500">On-screen text:</span> {c.on_screen_text.join(" · ")}</p> : null}
        <p><span className="text-neutral-500">Call to action:</span> {c.cta}</p>
        {sourceUrl && <p><a href={sourceUrl} className="underline">Download the source video</a> (use {c.source_clip.start_s}s to {c.source_clip.end_s}s)</p>}
        <p><span className="text-neutral-500">Pay:</span> {money(a.campaign.cpmCents, a.campaign.currency)} per 1,000 views{a.campaign.installBonusCents ? ` + ${money(a.campaign.installBonusCents, a.campaign.currency)} per install` : ""}{a.campaign.capPerPostCents !== null ? `, up to ${money(a.campaign.capPerPostCents, a.campaign.currency)} for this post` : ""}</p>
        {a.status === "accepted" && a.dueAt && <p className="text-neutral-500">Upload your cut by {a.dueAt.toLocaleString()}.</p>}
      </section>

      {canUpload && (
        <section className="card flex flex-col gap-3">
          <h2 className="font-medium">Upload your cut</h2>
          {a.submission?.status === "changes_requested" && <p className="text-sm text-amber-700 dark:text-amber-400">Changes requested{a.submission.reviewNote ? `: ${a.submission.reviewNote}` : "."}</p>}
          {a.submission?.status === "rejected" && <p className="text-sm text-red-700 dark:text-red-400">Your last cut was rejected{a.submission.reviewNote ? `: ${a.submission.reviewNote}` : "."} You can upload a new one.</p>}
          <p className="text-sm text-neutral-500">Vertical 9:16, no watermarks from other apps. We check every cut against the rest of the campaign, so make it your own.</p>
          <CutUpload assignmentId={a.id} />
        </section>
      )}

      {a.submission && ["checking", "needs_review"].includes(a.submission.status) && (
        <section className="card text-sm">Your cut is being checked. You&apos;ll be able to approve the post once it passes review.</section>
      )}

      {a.status === "approved" && !a.post?.creatorApprovedAt && <ApproveSection a={a} cutUrl={cutUrl} />}

      {a.post?.creatorApprovedAt && !a.post.url && (
        <section className="card flex flex-col gap-3 text-sm">
          <h2 className="font-medium">Post it, then paste the link</h2>
          <ol className="list-decimal pl-5">
            <li>Post the approved cut from {where}, with the caption below.</li>
            <li>Turn on {a.account?.platform === "instagram" ? "the Paid partnership label" : a.account?.platform === "tiktok" ? "Content disclosure → Branded content" : "Includes paid promotion"}.</li>
            <li>Paste the post&apos;s link here.</li>
          </ol>
          <form action={submitPostUrlAction} className="flex flex-wrap gap-2">
            <input type="hidden" name="assignment_id" value={a.id} />
            <input className="input min-w-80 flex-1" name="url" type="url" required placeholder="https://…" />
            <button className="btn">Submit link</button>
          </form>
        </section>
      )}

      {a.post?.url && (
        <section className="card text-sm">
          Posted: <a className="underline" href={a.post.url}>{a.post.url}</a>
          {a.post.ownershipVerified === null && <span className="text-neutral-500"> (we&apos;ll confirm it&apos;s on your account when we pull its stats)</span>}
        </section>
      )}

      {["accepted", "cut_submitted"].includes(a.status) && (
        <form action={withdrawAction} className="text-sm">
          <input type="hidden" name="assignment_id" value={a.id} />
          <button className="text-neutral-500 underline">Give this brief back</button>
        </form>
      )}
    </Shell>
  );
}

function ApproveSection({ a, cutUrl }: { a: AssignmentDetail; cutUrl: string | null }) {
  const c = a.brief.content;
  const where = a.account ? `${PLATFORM_LABEL[a.account.platform]} @${a.account.handle ?? "?"}` : "your account";
  const caption = [c.caption, a.trackingUrl ? `${a.trackingUrl}` : null, a.promoCode ? `Code ${a.promoCode}` : null].filter(Boolean).join("\n");
  return (
    <section className="card flex flex-col gap-3 text-sm">
      <h2 className="font-medium">Review and approve this post</h2>
      <p>Your cut passed review. Check exactly what goes out on {where}. Nothing is posted until you approve it.</p>
      {cutUrl ? <video src={cutUrl} controls className="max-h-[480px] w-auto self-start rounded-md" /> : <p className="text-neutral-500">(Video preview unavailable.)</p>}
      <div>
        <p className="text-neutral-500">Caption</p>
        <pre className="whitespace-pre-wrap rounded-md bg-neutral-100 p-3 dark:bg-neutral-800">{caption || "(none)"}</pre>
      </div>
      <p><span className="text-neutral-500">Disclosure:</span> {c.disclosure}</p>
      {a.account && <p className="text-neutral-500">Limit: {dailyPostCap(a.account.platform)} sponsored posts a day on this account.</p>}
      <form action={approvePostAction} className="flex flex-col gap-2">
        <input type="hidden" name="assignment_id" value={a.id} />
        <label className="flex items-start gap-2"><input type="checkbox" name="confirm_disclosure" required /> I&apos;ll post it with the paid-partnership / branded-content label on.</label>
        <label className="flex items-start gap-2"><input type="checkbox" name="confirm_account" required /> I&apos;ll post this exact cut once, only on {where}.</label>
        <button className="btn self-start">Approve this post</button>
      </form>
    </section>
  );
}
