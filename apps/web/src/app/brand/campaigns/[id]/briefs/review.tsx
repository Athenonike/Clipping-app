"use client";

import { useActionState, useMemo, useState, useTransition } from "react";
import type { BriefContent } from "@clipping/contracts";
import { Field, FormMessage, StatusPill } from "@/components/brand/ui";
import { decideBriefsAction, editBriefAction, type FormState } from "../../../actions";

type Brief = {
  id: string;
  status: string;
  content: BriefContent;
  predicted_band: string | null;
  experiment_arm: string | null;
  predicted_lift: number | null;
  assignment_count: number;
};

const FILTERS = [
  { key: "draft", label: "To review" },
  { key: "approved", label: "Approved" },
  { key: "open", label: "Live" },
  { key: "rejected", label: "Rejected" },
  { key: "all", label: "All" },
] as const;

const human = (s: string) => s.replace(/_/g, " ");

export function BriefReview({ campaignId, campaignStatus, briefs }: { campaignId: string; campaignStatus: string; briefs: Brief[] }) {
  const [filter, setFilter] = useState<(typeof FILTERS)[number]["key"]>(briefs.some((b) => b.status === "draft") ? "draft" : "all");
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [state, setState] = useState<FormState>();
  const [pending, start] = useTransition();
  const shown = useMemo(() => briefs.filter((b) => filter === "all" || b.status === filter), [briefs, filter]);
  const closed = campaignStatus === "completed" || campaignStatus === "cancelled";

  const decide = (decision: "approve" | "reject", ids: string[]) =>
    start(async () => {
      setState(await decideBriefsAction(campaignId, decision, ids));
      setSelected(new Set());
    });
  const toggle = (id: string) => setSelected((s) => { const n = new Set(s); if (n.has(id)) n.delete(id); else n.add(id); return n; });
  const selectable = shown.filter((b) => b.assignment_count === 0);

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center gap-2 text-sm">
        {FILTERS.map((f) => {
          const n = f.key === "all" ? briefs.length : briefs.filter((b) => b.status === f.key).length;
          return (
            <button key={f.key} type="button" onClick={() => { setFilter(f.key); setSelected(new Set()); }}
              className={`rounded-full border px-3 py-1 ${filter === f.key ? "border-neutral-900 bg-neutral-900 text-white dark:border-white dark:bg-white dark:text-neutral-900" : "border-neutral-300 dark:border-neutral-700"}`}>
              {f.label} <span className="tabular-nums opacity-70">{n}</span>
            </button>
          );
        })}
      </div>

      {!closed && selectable.length > 0 && (
        <div className="card flex flex-wrap items-center gap-3 p-3 text-sm">
          <label className="flex items-center gap-2">
            <input type="checkbox" checked={selected.size > 0 && selected.size === selectable.length}
              onChange={(e) => setSelected(e.target.checked ? new Set(selectable.map((b) => b.id)) : new Set())} />
            Select all shown
          </label>
          <span className="text-neutral-500">{selected.size} selected</span>
          <div className="ml-auto flex gap-2">
            <button type="button" className="rounded-md border border-neutral-300 px-3 py-1.5 disabled:opacity-50 dark:border-neutral-700" disabled={pending || !selected.size} onClick={() => decide("reject", [...selected])}>Reject</button>
            <button type="button" className="btn py-1.5" disabled={pending || !selected.size} onClick={() => decide("approve", [...selected])}>
              {campaignStatus === "active" ? "Approve and publish" : "Approve"}
            </button>
          </div>
          <div className="w-full"><FormMessage state={state} /></div>
        </div>
      )}

      {shown.length === 0 && <p className="text-sm text-neutral-500">Nothing here.</p>}
      <ul className="flex flex-col gap-3">
        {shown.map((b) => (
          <BriefCard key={b.id} brief={b} campaignId={campaignId} closed={closed} selected={selected.has(b.id)} onToggle={() => toggle(b.id)}
            onDecide={(d) => decide(d, [b.id])} pending={pending} campaignActive={campaignStatus === "active"} />
        ))}
      </ul>
    </div>
  );
}

function BriefCard({ brief: b, campaignId, closed, selected, onToggle, onDecide, pending, campaignActive }: {
  brief: Brief; campaignId: string; closed: boolean; selected: boolean; onToggle: () => void;
  onDecide: (d: "approve" | "reject") => void; pending: boolean; campaignActive: boolean;
}) {
  const [editing, setEditing] = useState(false);
  const taken = b.assignment_count > 0;
  const c = b.content;
  return (
    <li className="card flex flex-col gap-3">
      <div className="flex flex-wrap items-start gap-3">
        {!closed && !taken && <input type="checkbox" className="mt-1.5" checked={selected} onChange={onToggle} aria-label={`Select brief: ${c.hook_line}`} />}
        <div className="flex min-w-0 flex-1 flex-col gap-1">
          <p className="text-base font-medium">“{c.hook_line}”</p>
          <p className="flex flex-wrap gap-x-3 gap-y-1 text-xs text-neutral-500">
            <span>Hook: {human(c.hook_type)}</span>
            <span>Format: {human(c.format)}</span>
            {c.target_length_s && <span>{c.target_length_s} s</span>}
            <span>Clip {c.source_clip.start_s.toFixed(1)}–{c.source_clip.end_s.toFixed(1)} s</span>
            {b.predicted_band && <span>Predicted: {b.predicted_band}</span>}
            {taken && <span>{b.assignment_count} creator{b.assignment_count === 1 ? "" : "s"} working on it</span>}
          </p>
        </div>
        <StatusPill status={b.status === "open" ? "open" : b.status} />
      </div>

      {editing ? (
        <EditForm brief={b} campaignId={campaignId} onDone={() => setEditing(false)} />
      ) : (
        <div className="grid gap-3 text-sm sm:grid-cols-2">
          <div>
            <h4 className="mb-1 text-xs uppercase tracking-wide text-neutral-500">Shots</h4>
            <ol className="list-decimal pl-5">
              {c.shots.map((s, i) => <li key={i}>{s.description}{s.duration_s ? ` (${s.duration_s}s)` : ""}</li>)}
            </ol>
          </div>
          <div className="flex flex-col gap-2">
            {!!c.on_screen_text?.length && <p><span className="text-neutral-500">On screen: </span>{c.on_screen_text.join(" / ")}</p>}
            {c.caption && <p><span className="text-neutral-500">Caption: </span>{c.caption}</p>}
            <p><span className="text-neutral-500">CTA: </span>{c.cta}</p>
            <p><span className="text-neutral-500">Disclosure: </span>{c.disclosure}</p>
          </div>
        </div>
      )}

      {!closed && !taken && !editing && (
        <div className="flex gap-2 text-sm">
          <button type="button" className="underline" onClick={() => setEditing(true)}>Edit</button>
          <span className="ml-auto flex gap-2">
            {b.status !== "rejected" && <button type="button" disabled={pending} className="rounded-md border border-neutral-300 px-3 py-1 disabled:opacity-50 dark:border-neutral-700" onClick={() => onDecide("reject")}>Reject</button>}
            {(b.status === "draft" || b.status === "rejected") && (
              <button type="button" disabled={pending} className="btn py-1" onClick={() => onDecide("approve")}>{campaignActive ? "Approve and publish" : "Approve"}</button>
            )}
          </span>
        </div>
      )}
    </li>
  );
}

function EditForm({ brief, campaignId, onDone }: { brief: Brief; campaignId: string; onDone: () => void }) {
  const [state, action, pending] = useActionState<FormState, FormData>(editBriefAction.bind(null, campaignId, brief.id), undefined);
  const c = brief.content;
  const f = state?.fields ?? {};
  return (
    <form action={action} className="grid gap-3">
      <Field label="Hook line" error={f.hook_line}><input name="hook_line" className="input" defaultValue={c.hook_line} required /></Field>
      <Field label="Shots" error={f.shots} hint="One per line; end with (5s) to set a length">
        <textarea name="shots" className="input min-h-24" defaultValue={c.shots.map((s) => s.description + (s.duration_s ? ` (${s.duration_s}s)` : "")).join("\n")} />
      </Field>
      <Field label="On-screen text" hint="One line per caption card">
        <textarea name="on_screen_text" className="input min-h-16" defaultValue={(c.on_screen_text ?? []).join("\n")} />
      </Field>
      <Field label="Post caption"><textarea name="caption" className="input min-h-16" defaultValue={c.caption ?? ""} /></Field>
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="Call to action" error={f.cta}><input name="cta" className="input" defaultValue={c.cta} required /></Field>
        <Field label="Target length (seconds)" error={f.target_length_s}><input name="target_length_s" type="number" step="0.5" min="1" className="input" defaultValue={c.target_length_s ?? ""} /></Field>
      </div>
      <Field label="Paid-partnership disclosure" error={f.disclosure}><input name="disclosure" className="input" defaultValue={c.disclosure} required /></Field>
      <FormMessage state={state} />
      <div className="flex gap-2">
        <button className="btn" disabled={pending}>{pending ? "Saving…" : "Save"}</button>
        <button type="button" className="rounded-md border border-neutral-300 px-4 py-2 dark:border-neutral-700" onClick={onDone}>Close</button>
      </div>
    </form>
  );
}
