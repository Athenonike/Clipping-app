"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";
import type { UploadTicket } from "@clipping/contracts";

export function UploadForm() {
  const router = useRouter();
  const [status, setStatus] = useState<string>("");
  const [busy, setBusy] = useState(false);

  async function onChange(e: React.ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    if (!file) return;
    setBusy(true);
    try {
      setStatus("Requesting upload URL…");
      const res = await fetch("/api/uploads", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ filename: file.name, content_type: file.type || "video/mp4", bytes: file.size }),
      });
      if (!res.ok) throw new Error((await res.json()).error ?? res.statusText);
      const ticket = (await res.json()) as UploadTicket;

      setStatus(`Uploading ${(file.size / 1e6).toFixed(1)} MB…`);
      const put = await fetch(ticket.upload_url, { method: "PUT", body: file, headers: { "content-type": file.type || "video/mp4" } });
      if (!put.ok) throw new Error(`storage rejected the upload (${put.status})`);

      setStatus("Finishing…");
      const done = await fetch(`/api/uploads/${ticket.source_video_id}/complete`, { method: "POST" });
      if (!done.ok) throw new Error((await done.json()).error ?? done.statusText);
      setStatus("Uploaded. Ingest is queued.");
      router.refresh();
    } catch (err) {
      setStatus(`Upload failed: ${(err as Error).message}`);
    } finally {
      setBusy(false);
      e.target.value = "";
    }
  }

  return (
    <div className="flex flex-col gap-2">
      <input type="file" accept="video/*" onChange={onChange} disabled={busy} />
      {status && <p className="text-sm text-neutral-500">{status}</p>}
    </div>
  );
}
