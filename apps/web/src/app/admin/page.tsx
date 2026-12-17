import Link from "next/link";
import { Shell } from "@/components/shell";
import { requireRole } from "@/lib/auth";
import { createClient } from "@/lib/supabase/server";
import { PingButton } from "./ping-button";

export default async function AdminHome() {
  const user = await requireRole("admin");
  const supabase = await createClient();
  const { data: jobs } = await supabase
    .from("jobs")
    .select("id, type, status, attempts, last_error, created_at")
    .order("created_at", { ascending: false })
    .limit(25);

  return (
    <Shell user={user} title="Admin">
      <section className="card flex flex-col gap-3">
        <h2 className="font-medium">Queue health</h2>
        <PingButton />
      </section>
      <section className="card">
        <Link href="/admin/patterns" className="font-medium underline">Pattern library</Link>
        <p className="text-sm text-neutral-500">What breakout Shorts and Reels have in common, rebuilt weekly.</p>
      </section>
      <section className="card">
        <h2 className="mb-3 font-medium">Recent jobs</h2>
        <table className="w-full text-sm">
          <thead className="text-left text-neutral-500">
            <tr><th className="py-1">Type</th><th>Status</th><th>Attempts</th><th>Created</th><th>Error</th></tr>
          </thead>
          <tbody>
            {(jobs ?? []).map((j) => (
              <tr key={j.id} className="border-t border-neutral-100 align-top dark:border-neutral-800">
                <td className="py-1 font-mono">{j.type}</td>
                <td>{j.status}</td>
                <td>{j.attempts}</td>
                <td>{new Date(j.created_at).toLocaleString()}</td>
                <td className="max-w-xs truncate text-red-600">{j.last_error}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
    </Shell>
  );
}
