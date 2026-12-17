import Link from "next/link";

/** Labelled form field with an inline error. Children are the input itself. */
export function Field({ label, error, hint, children }: { label: string; error?: string; hint?: string; children: React.ReactNode }) {
  return (
    <label className="flex flex-col gap-1 text-sm">
      <span className="font-medium">{label}</span>
      {children}
      {error ? <span className="text-red-600">{error}</span> : hint ? <span className="text-neutral-500">{hint}</span> : null}
    </label>
  );
}

export function FormMessage({ state }: { state?: { error?: string; ok?: string } }) {
  if (state?.error) return <p role="alert" className="text-sm text-red-600">{state.error}</p>;
  if (state?.ok) return <p role="status" className="text-sm text-green-700 dark:text-green-400">{state.ok}</p>;
  return null;
}

const STATUS_STYLE: Record<string, string> = {
  draft: "bg-neutral-100 text-neutral-700 dark:bg-neutral-800 dark:text-neutral-300",
  funded: "bg-blue-50 text-blue-800 dark:bg-blue-950 dark:text-blue-200",
  active: "bg-green-50 text-green-800 dark:bg-green-950 dark:text-green-200",
  open: "bg-green-50 text-green-800 dark:bg-green-950 dark:text-green-200",
  approved: "bg-blue-50 text-blue-800 dark:bg-blue-950 dark:text-blue-200",
  paused: "bg-amber-50 text-amber-800 dark:bg-amber-950 dark:text-amber-200",
  rejected: "bg-red-50 text-red-800 dark:bg-red-950 dark:text-red-200",
  failed: "bg-red-50 text-red-800 dark:bg-red-950 dark:text-red-200",
  cancelled: "bg-neutral-100 text-neutral-500 dark:bg-neutral-800",
};

/** A status word in a pill. The word itself carries the meaning; color only helps scanning. */
export function StatusPill({ status }: { status: string }) {
  return <span className={`inline-block rounded-full px-2 py-0.5 text-xs font-medium ${STATUS_STYLE[status] ?? STATUS_STYLE.draft}`}>{status.replace(/_/g, " ")}</span>;
}

export function Stat({ label, value, sub }: { label: string; value: string; sub?: string }) {
  return (
    <div className="card flex flex-col gap-1 p-4">
      <span className="text-xs uppercase tracking-wide text-neutral-500">{label}</span>
      <span className="text-2xl font-semibold tabular-nums">{value}</span>
      {sub && <span className="text-xs text-neutral-500">{sub}</span>}
    </div>
  );
}

export function CampaignTabs({ id, current }: { id: string; current: "overview" | "briefs" | "results" | "edit" }) {
  const tabs = [
    { key: "overview", href: `/brand/campaigns/${id}`, label: "Overview" },
    { key: "briefs", href: `/brand/campaigns/${id}/briefs`, label: "Briefs" },
    { key: "results", href: `/brand/campaigns/${id}/results`, label: "Results" },
  ];
  return (
    <nav className="flex gap-1 border-b border-neutral-200 text-sm dark:border-neutral-800">
      <Link href="/brand" className="mr-3 py-2 text-neutral-500 hover:text-neutral-900 dark:hover:text-white">← Campaigns</Link>
      {tabs.map((t) => (
        <Link
          key={t.key}
          href={t.href}
          aria-current={current === t.key ? "page" : undefined}
          className={`-mb-px border-b-2 px-3 py-2 ${current === t.key ? "border-neutral-900 font-medium dark:border-white" : "border-transparent text-neutral-500 hover:text-neutral-900 dark:hover:text-white"}`}
        >
          {t.label}
        </Link>
      ))}
    </nav>
  );
}
