import { Shell } from "@/components/shell";
import { requireRole } from "@/lib/auth";
import { createClient } from "@/lib/supabase/server";
import { UploadForm } from "./upload-form";

export default async function BrandHome() {
  const user = await requireRole("brand");
  const supabase = await createClient();
  // Read through Supabase as the user: RLS limits this to the user's org (admins see all).
  const { data: videos } = await supabase
    .from("source_videos")
    .select("id, original_filename, status, bytes, created_at")
    .order("created_at", { ascending: false })
    .limit(20);

  return (
    <Shell user={user} title="Brand dashboard">
      <section className="card flex flex-col gap-3">
        <h2 className="font-medium">Upload a source video</h2>
        <p className="text-sm text-neutral-500">The file goes straight to storage. When it lands, ingest is queued for the media service.</p>
        <UploadForm />
      </section>
      <section className="card">
        <h2 className="mb-3 font-medium">Recent uploads</h2>
        {!videos?.length ? (
          <p className="text-sm text-neutral-500">Nothing yet.</p>
        ) : (
          <table className="w-full text-sm">
            <thead className="text-left text-neutral-500">
              <tr><th className="py-1">File</th><th>Status</th><th>Size (MB)</th><th>Uploaded</th></tr>
            </thead>
            <tbody>
              {videos.map((v) => (
                <tr key={v.id} className="border-t border-neutral-100 dark:border-neutral-800">
                  <td className="py-1">{v.original_filename}</td>
                  <td>{v.status}</td>
                  <td>{v.bytes ? (Number(v.bytes) / 1e6).toFixed(1) : "–"}</td>
                  <td>{new Date(v.created_at).toLocaleString()}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
    </Shell>
  );
}
