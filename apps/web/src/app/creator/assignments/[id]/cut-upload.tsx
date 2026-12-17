"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";

/** Upload the creator's cut straight to storage with a signed URL, then hand it to review. */
export function CutUpload({ assignmentId }: { assignmentId: string }) {
  const router = useRouter();
  const [status, setStatus] = useState("");
  const [busy, setBusy] = useState(false);

  async function onChange(e: React.ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    if (!file) return;
    setBusy(true);
    try {
      const type = file.type || "video/mp4";
      setStatus("Preparing upload…");
      const res = await fetch(`/api/creator/assignments/${assignmentId}/submissions`, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ filename: file.name, content_type: type, bytes: file.size }),
      });
      if (!res.ok) throw new Error((await res.json()).error ?? res.statusText);
      const ticket = (await res.json()) as { submission_id: string; upload_url: string };
      setStatus(`Uploading ${(file.size / 1e6).toFixed(1)} MB…`);
      const put = await fetch(ticket.upload_url, { method: "PUT", body: file, headers: { "content-type": type } });
      if (!put.ok) throw new Error(`storage rejected the upload (${put.status})`);
      setStatus("Sending to review…");
      const done = await fetch(`/api/creator/submissions/${ticket.submission_id}/complete`, { method: "POST" });
      if (!done.ok) throw new Error((await done.json()).error ?? done.statusText);
      setStatus("Uploaded. We'll check it and let you know.");
      router.refresh();
    } catch (err) {
      setStatus(`Upload failed: ${(err as Error).message}`);
    } finally {
      setBusy(false);
      e.target.value = "";
    }
  }

  return (
    <div className="flex flex-col gap-2 text-sm">
      <input type="file" accept="video/*" onChange={onChange} disabled={busy} />
      {status && <p className="text-neutral-500">{status}</p>}
    </div>
  );
}
