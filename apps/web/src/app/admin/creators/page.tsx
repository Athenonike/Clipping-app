import { Flash } from "@/components/flash";
import { Shell } from "@/components/shell";
import { requireRole } from "@/lib/auth";
import { getPool } from "@/lib/db";
import { PLATFORM_LABEL } from "@/lib/creator/config";
import type { Platform } from "@clipping/contracts";
import { overrideVettingAction } from "./actions";

interface Row {
  creator_id: string; display_name: string | null; creator_tier: string; bot_risk: number | null; account_id: string | null;
  platform: Platform | null; handle: string | null; follower_count: number | null; vet_tier: string | null; vet_by: string | null;
  vet_reason: string | null; metrics: Record<string, unknown> | null;
}

export default async function AdminCreators({ searchParams }: { searchParams: Promise<{ error?: string; saved?: string }> }) {
  const user = await requireRole("admin");
  const q = await searchParams;
  const { rows } = await getPool().query<Row>(
    `select c.id as creator_id, c.display_name, c.tier as creator_tier, c.bot_risk, s.id as account_id, s.platform, s.handle,
            s.follower_count, v.tier as vet_tier, v.computed_by as vet_by, v.override_reason as vet_reason, v.metrics
       from public.creators c
       left join public.social_accounts s on s.creator_id = c.id and s.revoked_at is null
       left join lateral (select tier, computed_by, override_reason, metrics from public.account_vetting av
                           where av.social_account_id = s.id order by av.created_at desc limit 1) v on true
      order by c.created_at desc, s.platform
      limit 300`,
  );

  return (
    <Shell user={user} title="Creators and vetting">
      <Flash error={q.error} success={q.saved ? "Override saved." : null} />
      <table className="card w-full text-sm">
        <thead className="text-left text-neutral-500">
          <tr><th className="py-1">Creator</th><th>Tier</th><th>Bot risk</th><th>Account</th><th>Followers</th><th>Median views</th><th>Account tier</th><th>Override</th></tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={`${r.creator_id}:${r.account_id}`} className="border-t border-neutral-100 align-top dark:border-neutral-800">
              <td className="py-1">{r.display_name ?? r.creator_id.slice(0, 8)}</td>
              <td>{r.creator_tier}</td>
              <td>{r.bot_risk !== null ? r.bot_risk.toFixed(2) : "–"}</td>
              <td>{r.platform ? `${PLATFORM_LABEL[r.platform]} @${r.handle ?? "?"}` : "–"}</td>
              <td>{r.follower_count?.toLocaleString() ?? "–"}</td>
              <td>{typeof r.metrics?.median_views === "number" ? Math.round(r.metrics.median_views).toLocaleString() : "–"}</td>
              <td>{r.vet_tier ?? "–"}{r.vet_by === "admin" ? ` (admin: ${r.vet_reason})` : ""}{Array.isArray(r.metrics?.flags) && r.metrics.flags.length ? <div className="text-xs text-amber-700">{(r.metrics.flags as string[]).join(", ")}</div> : null}</td>
              <td>
                {r.account_id && (
                  <form action={overrideVettingAction} className="flex gap-1">
                    <input type="hidden" name="social_account_id" value={r.account_id} />
                    <select name="tier" className="input py-1" defaultValue={r.vet_tier ?? "c"}>
                      <option value="a">A</option><option value="b">B</option><option value="c">C</option><option value="rejected">Rejected</option>
                    </select>
                    <input name="reason" className="input w-40 py-1" placeholder="Reason" required minLength={5} />
                    <button className="btn py-1">Save</button>
                  </form>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </Shell>
  );
}
