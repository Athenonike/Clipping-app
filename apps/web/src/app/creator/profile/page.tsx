import { Flash } from "@/components/flash";
import { Shell } from "@/components/shell";
import { requireRole } from "@/lib/auth";
import { NICHES } from "@/lib/creator/config";
import { getCreatorHome } from "@/lib/creator/home";
import { saveProfileAction } from "../actions";

export default async function ProfilePage({ searchParams }: { searchParams: Promise<{ error?: string; saved?: string }> }) {
  const user = await requireRole("creator");
  const q = await searchParams;
  const { profile } = await getCreatorHome(user);
  return (
    <Shell user={user} title="Your profile">
      <Flash error={q.error} success={q.saved ? "Saved." : null} />
      <form action={saveProfileAction} className="card flex max-w-xl flex-col gap-4">
        <label className="flex flex-col gap-1 text-sm">
          Display name
          <input className="input" name="display_name" required maxLength={60} defaultValue={profile.displayName ?? ""} />
        </label>
        <fieldset className="flex flex-col gap-2 text-sm">
          <legend className="mb-1">Niches (up to 5). Briefs in your niches show first.</legend>
          <div className="flex flex-wrap gap-3">
            {NICHES.map((n) => (
              <label key={n} className="flex items-center gap-1">
                <input type="checkbox" name="niches" value={n} defaultChecked={profile.niches.includes(n)} /> {n}
              </label>
            ))}
          </div>
        </fieldset>
        <label className="flex flex-col gap-1 text-sm">
          Country (two letters)
          <input className="input w-24" name="country" maxLength={2} defaultValue={profile.country ?? ""} placeholder="US" />
        </label>
        <label className="flex flex-col gap-1 text-sm">
          Minimum rate per 1,000 views, in dollars (optional)
          <input className="input w-32" name="min_cpm" inputMode="decimal" defaultValue={profile.minCpmCents !== null ? (profile.minCpmCents / 100).toFixed(2) : ""} placeholder="2.00" />
        </label>
        <button className="btn self-start">Save</button>
      </form>
    </Shell>
  );
}
