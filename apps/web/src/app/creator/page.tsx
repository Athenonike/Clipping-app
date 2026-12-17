import { Shell } from "@/components/shell";
import { requireRole } from "@/lib/auth";
import { createClient } from "@/lib/supabase/server";

export default async function CreatorHome() {
  const user = await requireRole("creator");
  const supabase = await createClient();
  const [{ data: creator }, { count: openBriefs }, { data: accounts }] = await Promise.all([
    supabase.from("creators").select("tier, niches, payouts_enabled").eq("user_id", user.id).maybeSingle(),
    supabase.from("briefs").select("id", { count: "exact", head: true }).eq("status", "open"),
    supabase.from("social_accounts").select("platform, handle, follower_count").is("revoked_at", null),
  ]);

  return (
    <Shell user={user} title="Creator dashboard">
      <div className="grid gap-4 sm:grid-cols-3">
        <div className="card"><p className="text-sm text-neutral-500">Tier</p><p className="text-2xl font-semibold">{creator?.tier ?? "–"}</p></div>
        <div className="card"><p className="text-sm text-neutral-500">Open briefs</p><p className="text-2xl font-semibold">{openBriefs ?? 0}</p></div>
        <div className="card"><p className="text-sm text-neutral-500">Payouts</p><p className="text-2xl font-semibold">{creator?.payouts_enabled ? "On" : "Not set up"}</p></div>
      </div>
      <section className="card">
        <h2 className="mb-2 font-medium">Connected accounts</h2>
        {!accounts?.length ? (
          <p className="text-sm text-neutral-500">Connect Instagram, TikTok or YouTube to get vetted. (Coming in the creator portal workstream.)</p>
        ) : (
          <ul className="text-sm">{accounts.map((a) => <li key={`${a.platform}:${a.handle}`}>{a.platform}: @{a.handle} ({a.follower_count ?? "?"} followers)</li>)}</ul>
        )}
      </section>
    </Shell>
  );
}
