import { Flash } from "@/components/flash";
import { Shell } from "@/components/shell";
import { requireRole } from "@/lib/auth";
import { PLATFORM_LABEL, PLATFORMS } from "@/lib/creator/config";
import { getCreatorHome } from "@/lib/creator/home";
import { oauthMode } from "@/lib/creator/oauth";
import { disconnectAction } from "../actions";

const fmt = (n: unknown) => (typeof n === "number" ? n.toLocaleString("en-US", { maximumFractionDigits: 1 }) : "–");

export default async function AccountsPage({ searchParams }: { searchParams: Promise<{ error?: string; connected?: string; disconnected?: string }> }) {
  const user = await requireRole("creator");
  const q = await searchParams;
  const { accounts } = await getCreatorHome(user);
  const mock = oauthMode() === "mock";
  const success = q.connected ? `${PLATFORM_LABEL[q.connected as keyof typeof PLATFORM_LABEL] ?? "Account"} connected. Vetting runs in the next few minutes.` : q.disconnected ? "Account disconnected." : null;

  return (
    <Shell user={user} title="Connected accounts">
      <Flash error={q.error} success={success} />
      <section className="card flex flex-col gap-3 text-sm">
        <p>
          Connect the accounts you post from. Signing in proves the account is yours and lets us read its stats to vet
          it and to count your views. We never post anything without your approval of that exact post, and you can
          disconnect at any time here or in the platform&apos;s settings.
        </p>
        <ul className="list-disc pl-5 text-neutral-600 dark:text-neutral-400">
          <li>Instagram needs a Creator or Business account.</li>
          <li>We read your recent posts&apos; views and engagement, follower count and audience breakdown.</li>
        </ul>
        {mock && <p className="text-amber-700 dark:text-amber-400">Local test mode: connections use a stand-in sign-in page, not the real platforms.</p>}
        <div className="flex flex-wrap gap-3">
          {PLATFORMS.map((p) => (
            <a key={p} href={`/api/social/${p}/connect`} className="btn">Connect {PLATFORM_LABEL[p]}</a>
          ))}
        </div>
      </section>

      <section className="card">
        <h2 className="mb-3 font-medium">Your accounts</h2>
        {!accounts.length ? (
          <p className="text-sm text-neutral-500">Nothing connected yet.</p>
        ) : (
          <table className="w-full text-sm">
            <thead className="text-left text-neutral-500">
              <tr><th className="py-1">Account</th><th>Followers</th><th>Vetting</th><th>Median views</th><th>Engagement</th><th /></tr>
            </thead>
            <tbody>
              {accounts.map((a) => (
                <tr key={a.id} className="border-t border-neutral-100 align-top dark:border-neutral-800">
                  <td className="py-1">{PLATFORM_LABEL[a.platform]} @{a.handle ?? "?"}</td>
                  <td>{fmt(a.followerCount)}</td>
                  <td>
                    {a.vettingPending ? "Running…" : a.vettingTier ? (a.vettingTier === "rejected" ? "Not approved" : `Tier ${a.vettingTier.toUpperCase()}`) : "Waiting"}
                    {a.vettingBy === "admin" && <span className="text-neutral-500"> (reviewed)</span>}
                  </td>
                  <td>{fmt(a.metrics?.median_views)}</td>
                  <td>{typeof a.metrics?.engagement_rate === "number" ? `${(a.metrics.engagement_rate * 100).toFixed(1)}%` : "–"}</td>
                  <td className="text-right">
                    <form action={disconnectAction}>
                      <input type="hidden" name="social_account_id" value={a.id} />
                      <button className="text-red-700 underline dark:text-red-400">Disconnect</button>
                    </form>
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
