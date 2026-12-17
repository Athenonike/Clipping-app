"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";
import type { UploadTicket } from "@clipping/contracts";

/** PUT the file to the signed URL with XHR, because fetch() cannot report upload progress. */
function putWithProgress(url: string, file: File, onProgress: (fraction: number) => void): Promise<number> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("PUT", url);
    xhr.setRequestHeader("content-type", file.type || "video/mp4");
    xhr.upload.onprogress = (e) => e.lengthComputable && onProgress(e.loaded / e.total);
    xhr.onload = () => resolve(xhr.status);
    xhr.onerror = () => reject(new Error("network error during upload"));
    xhr.send(file);
  });
}

/** Source video upload for a campaign: signed URL → direct PUT to storage with progress → complete (queues ingest). */
export function UploadForm({ campaignId, disabled }: { campaignId: string; disabled?: boolean }) {
  const router = useRouter();
  const [status, setStatus] = useState("");
  const [progress, setProgress] = useState<number | null>(null);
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
        body: JSON.stringify({ filename: file.name, content_type: file.type || "video/mp4", bytes: file.size, campaign_id: campaignId }),
      });
      if (!res.ok) throw new Error((await res.json()).error ?? res.statusText);
      const ticket = (await res.json()) as UploadTicket;

      setStatus(`Uploading ${(file.size / 1e6).toFixed(1)} MB…`);
      setProgress(0);
      const code = await putWithProgress(ticket.upload_url, file, setProgress);
      if (code < 200 || code >= 300) throw new Error(`storage rejected the upload (${code})`);

      setStatus("Finishing…");
      const done = await fetch(`/api/uploads/${ticket.source_video_id}/complete`, { method: "POST" });
      if (!done.ok) throw new Error((await done.json()).error ?? done.statusText);
      setStatus("Uploaded. We are finding the best moments now; this takes a few minutes.");
      router.refresh();
    } catch (err) {
      setStatus(`Upload failed: ${(err as Error).message}`);
    } finally {
      setBusy(false);
      setProgress(null);
      e.target.value = "";
    }
  }

  return (
    <div className="flex flex-col gap-2">
      <input type="file" accept="video/*" onChange={onChange} disabled={busy || disabled} aria-label="Source video file" />
      {progress !== null && (
        <div className="flex items-center gap-3">
          <progress value={progress} max={1} className="h-2 w-64" aria-label="Upload progress" />
          <span className="text-sm tabular-nums text-neutral-500">{Math.round(progress * 100)}%</span>
        </div>
      )}
      {status && <p className="text-sm text-neutral-500" role="status">{status}</p>}
    </div>
  );
}
