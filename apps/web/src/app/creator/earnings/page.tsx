import { Shell } from "@/components/shell";
import { requireRole } from "@/lib/auth";
import { PLATFORM_LABEL } from "@/lib/creator/config";
import { getEarnings, money } from "@/lib/creator/earnings";

export default async function EarningsPage() {
  const user = await requireRole("creator");
  const { totals, posts, ledger } = user.creatorId ? await getEarnings(user) : { totals: [], posts: [], ledger: [] };
  const t = totals[0];
  const cur = t?.currency ?? "USD";

  return (
    <Shell user={user} title="Earnings">
      <div className="grid gap-4 sm:grid-cols-4">
        <div className="card"><p className="text-sm text-neutral-500">Earned</p><p className="text-2xl font-semibold">{money(t?.earnedCents ?? 0, cur)}</p></div>
        <div className="card"><p className="text-sm text-neutral-500">On hold</p><p className="text-2xl font-semibold">{money(t?.heldCents ?? 0, cur)}</p></div>
        <div className="card"><p className="text-sm text-neutral-500">Released</p><p className="text-2xl font-semibold">{money(t?.releasedCents ?? 0, cur)}</p></div>
        <div className="card"><p className="text-sm text-neutral-500">Paid out</p><p className="text-2xl font-semibold">{money(Math.abs(t?.paidCents ?? 0), cur)}</p></div>
      </div>
      <p className="text-sm text-neutral-500">
        Earnings are held 7 to 14 days while views are verified, then paid weekly. Payout setup (Stripe) is coming soon.
      </p>

      <section className="card">
        <h2 className="mb-3 font-medium">By post</h2>
        {!posts.length ? <p className="text-sm text-neutral-500">No posts yet.</p> : (
          <table className="w-full text-sm">
            <thead className="text-left text-neutral-500"><tr><th className="py-1">Post</th><th>Campaign</th><th className="text-right">Views</th><th className="text-right">Installs</th><th className="text-right">Estimate</th><th className="text-right">Credited</th></tr></thead>
            <tbody>
              {posts.map((p) => (
                <tr key={p.postId} className="border-t border-neutral-100 dark:border-neutral-800">
                  <td className="py-1">{p.url ? <a href={p.url} className="underline">{PLATFORM_LABEL[p.platform]}</a> : PLATFORM_LABEL[p.platform]}{p.postedAt ? `, ${p.postedAt.toLocaleDateString()}` : ""}</td>
                  <td>{p.campaignName}</td>
                  <td className="text-right">{p.views?.toLocaleString() ?? "–"}</td>
                  <td className="text-right">{p.installs}</td>
                  <td className="text-right text-neutral-500">{money(p.estimateCents, cur)}</td>
                  <td className="text-right">{money(p.ledgerCents, cur)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        <p className="mt-2 text-xs text-neutral-500">Estimate = latest views × rate + install bonus, capped per post, before verification. Credited = what has been booked to you.</p>
      </section>

      <section className="card">
        <h2 className="mb-3 font-medium">History</h2>
        {!ledger.length ? <p className="text-sm text-neutral-500">Nothing yet.</p> : (
          <table className="w-full text-sm">
            <thead className="text-left text-neutral-500"><tr><th className="py-1">Date</th><th>Type</th><th>Campaign</th><th className="text-right">Amount</th></tr></thead>
            <tbody>
              {ledger.map((l) => (
                <tr key={l.id} className="border-t border-neutral-100 dark:border-neutral-800">
                  <td className="py-1">{l.createdAt.toLocaleDateString()}</td><td>{l.entryType}{l.memo ? ` (${l.memo})` : ""}</td><td>{l.campaignName}</td>
                  <td className="text-right">{money(l.amountCents, l.currency)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
    </Shell>
  );
}
