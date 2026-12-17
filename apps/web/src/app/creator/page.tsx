import Link from "next/link";
import { Shell } from "@/components/shell";
import { requireRole } from "@/lib/auth";
import { PLATFORM_LABEL } from "@/lib/creator/config";
import { getCreatorHome, nextStep } from "@/lib/creator/home";

export default async function CreatorHomePage() {
  const user = await requireRole("creator");
  if (!user.creatorId) {
    return <Shell user={user} title="Creator dashboard"><p className="card text-sm">This account has no creator profile. Sign up as a creator to use the portal.</p></Shell>;
  }
  const { profile, accounts, assignments } = await getCreatorHome(user);

  const steps = [
    { done: !!profile.displayName && profile.niches.length > 0, label: "Fill in your profile and niches", href: "/creator/profile" },
    { done: accounts.length > 0, label: "Connect Instagram, TikTok or YouTube", href: "/creator/accounts" },
    { done: profile.tier !== "unvetted", label: "Get vetted (automatic, a few minutes after connecting)", href: "/creator/accounts" },
    { done: profile.payoutsEnabled, label: "Set up payouts (coming soon)", href: "/creator/earnings" },
  ];
  const onboarding = steps.some((s) => !s.done);

  return (
    <Shell user={user} title="Creator dashboard">
      <div className="grid gap-4 sm:grid-cols-3">
        <div className="card"><p className="text-sm text-neutral-500">Tier</p><p className="text-2xl font-semibold">{profile.tier === "unvetted" ? "Not vetted yet" : profile.tier === "rejected" ? "Not approved" : profile.tier.toUpperCase()}</p></div>
        <div className="card"><p className="text-sm text-neutral-500">Connected accounts</p><p className="text-2xl font-semibold">{accounts.length}</p></div>
        <div className="card"><p className="text-sm text-neutral-500">Active briefs</p><p className="text-2xl font-semibold">{assignments.filter((a) => a.status !== "posted").length}</p></div>
      </div>

      {onboarding && (
        <section className="card">
          <h2 className="mb-2 font-medium">Get set up</h2>
          <ol className="flex flex-col gap-1 text-sm">
            {steps.map((s) => (
              <li key={s.label}>{s.done ? "✓" : "○"} <Link href={s.href} className={s.done ? "text-neutral-500" : "underline"}>{s.label}</Link></li>
            ))}
          </ol>
        </section>
      )}

      <section className="card">
        <div className="mb-3 flex items-center justify-between">
          <h2 className="font-medium">Your briefs</h2>
          <Link href="/creator/briefs" className="text-sm underline">Find briefs</Link>
        </div>
        {!assignments.length ? (
          <p className="text-sm text-neutral-500">No briefs yet. Pick one from the marketplace once you&apos;re vetted.</p>
        ) : (
          <table className="w-full text-sm">
            <thead className="text-left text-neutral-500"><tr><th className="py-1">Hook</th><th>Campaign</th><th>Account</th><th>Next step</th><th>Due</th></tr></thead>
            <tbody>
              {assignments.map((a) => (
                <tr key={a.id} className="border-t border-neutral-100 align-top dark:border-neutral-800">
                  <td className="py-1"><Link href={`/creator/assignments/${a.id}`} className="underline">{a.hookLine}</Link></td>
                  <td>{a.campaignName}</td>
                  <td>{a.platform ? `${PLATFORM_LABEL[a.platform]} @${a.handle ?? "?"}` : "–"}</td>
                  <td>{nextStep(a.status, a.submissionStatus)}</td>
                  <td>{a.dueAt && a.status === "accepted" ? a.dueAt.toLocaleString() : "–"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
    </Shell>
  );
}
