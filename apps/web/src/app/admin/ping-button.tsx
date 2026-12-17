"use client";

import { useState } from "react";

export function PingButton() {
  const [out, setOut] = useState("");
  async function ping() {
    setOut("Enqueued, waiting for the media worker…");
    const res = await fetch("/api/jobs/ping", { method: "POST" });
    const { id, error } = await res.json();
    if (!res.ok) return setOut(`Failed: ${error}`);
    for (let i = 0; i < 40; i++) {
      await new Promise((r) => setTimeout(r, 500));
      const job = await (await fetch(`/api/jobs/${id}`)).json();
      if (["succeeded", "failed", "dead"].includes(job.status)) {
        return setOut(job.status === "succeeded" ? `Round trip OK via ${job.result.worker}` : `Job ${job.status}: ${job.last_error}`);
      }
    }
    setOut("No answer after 20s. Is the media worker running?");
  }
  return (
    <div className="flex items-center gap-3">
      <button className="btn" onClick={ping}>Send test job</button>
      <span className="text-sm text-neutral-500">{out}</span>
    </div>
  );
}
