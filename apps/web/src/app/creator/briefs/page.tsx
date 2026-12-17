import Link from "next/link";
import { Flash } from "@/components/flash";
import { Shell } from "@/components/shell";
import { requireRole } from "@/lib/auth";
import { PLATFORM_LABEL } from "@/lib/creator/config";
import { money } from "@/lib/creator/earnings";
import { listMarketplace } from "@/lib/creator/marketplace";
import { acceptBriefAction } from "../actions";

const label = (s: string) => s.replace(/_/g, " ");

export default async function BriefsPage({ searchParams }: { searchParams: Promise<{ error?: string; all?: string }> }) {
  const user = await requireRole("creator");
  const q = await searchParams;
  const onlyMatching = q.all !== "1";
  const briefs = user.creatorId ? await listMarketplace(user, { onlyMatching }) : [];

  return (
    <Shell user={user} title="Briefs">
      <Flash error={q.error} />
      <p className="text-sm text-neutral-500">
        {onlyMatching ? <>Showing briefs in your niches. <Link href="/creator/briefs?all=1" className="underline">Show all</Link></> : <>Showing all open briefs. <Link href="/creator/briefs" className="underline">Only my niches</Link></>}
      </p>
      {!briefs.length && <p className="card text-sm text-neutral-500">No open briefs right now. New ones appear as brands launch campaigns.</p>}
      {briefs.map((b) => (
        <article key={b.briefId} className="card flex flex-col gap-3">
          <div className="flex flex-wrap items-baseline justify-between gap-2">
            <h2 className="text-lg font-medium">&ldquo;{b.content.hook_line}&rdquo;</h2>
            <span className="text-sm text-neutral-500">{b.brandName} · {b.campaignName}</span>
          </div>
          <dl className="grid grid-cols-2 gap-x-6 gap-y-1 text-sm sm:grid-cols-4">
            <div><dt className="text-neutral-500">Pay</dt><dd>{money(b.cpmCents, b.currency)} / 1,000 views{b.installBonusCents ? ` + ${money(b.installBonusCents, b.currency)} / install` : ""}</dd></div>
            <div><dt className="text-neutral-500">Cap per post</dt><dd>{b.capPerPostCents !== null ? money(b.capPerPostCents, b.currency) : "None"}</dd></div>
            <div><dt className="text-neutral-500">Format</dt><dd>{label(b.content.format)}{b.content.target_length_s ? `, ~${b.content.target_length_s}s` : ""}</dd></div>
            <div><dt className="text-neutral-500">Platforms</dt><dd>{b.platforms.map((p) => PLATFORM_LABEL[p]).join(", ")}</dd></div>
          </dl>
          <ol className="list-decimal pl-5 text-sm">
            {b.content.shots.slice(0, 4).map((s, i) => <li key={i}>{s.description}{s.duration_s ? ` (${s.duration_s}s)` : ""}</li>)}
          </ol>
          {b.belowRate && <p className="text-sm text-amber-700 dark:text-amber-400">Below your minimum rate.</p>}
          {b.blockedReason ? (
            <p className="text-sm text-neutral-500">{b.blockedReason}</p>
          ) : (
            <form action={acceptBriefAction} className="flex flex-wrap items-center gap-2 text-sm">
              <input type="hidden" name="brief_id" value={b.briefId} />
              <label className="flex items-center gap-2">
                Post from
                <select name="social_account_id" className="input" required>
                  {b.accounts.map((a) => <option key={a.id} value={a.id}>{PLATFORM_LABEL[a.platform]} @{a.handle ?? "?"}</option>)}
                </select>
              </label>
              <button className="btn">Take this brief</button>
            </form>
          )}
        </article>
      ))}
    </Shell>
  );
}

