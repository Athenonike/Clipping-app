// Display helpers for the pattern library admin page (virality brief V2).

export type PatternStats = {
  kind?: "boost" | "avoid";
  n_viral?: number;
  n_normal?: number;
  share_viral?: number;
  share_normal?: number;
  ratio_ci_low?: number;
  ratio_ci_high?: number;
  q_value?: number;
  accounts?: number;
};

export type PatternRow = {
  id: string;
  niche: string | null;
  name: string;
  description: string | null;
  cluster_key: string;
  viral_ratio: number | null;
  example_video_ids: string[];
  stats: PatternStats;
};

export function formatRatio(r: number | null | undefined): string {
  if (r == null || !Number.isFinite(r)) return "–";
  if (r >= 10) return `${Math.round(r)}x`;
  return `${r.toFixed(r < 1 ? 2 : 1)}x`;
}

export function formatShare(x: number | null | undefined): string {
  return x == null ? "–" : `${Math.round(x * 100)}%`;
}

export function formatInterval(s: PatternStats): string {
  if (s.ratio_ci_low == null || s.ratio_ci_high == null) return "";
  return `${formatRatio(s.ratio_ci_low)} to ${formatRatio(s.ratio_ci_high)}`;
}

/** Boost patterns first (strongest lower bound first), then avoid patterns (strongest first). */
export function sortPatterns(rows: PatternRow[]): PatternRow[] {
  const boost = rows.filter((r) => r.stats.kind !== "avoid");
  const avoid = rows.filter((r) => r.stats.kind === "avoid");
  boost.sort((a, b) => (b.stats.ratio_ci_low ?? 0) - (a.stats.ratio_ci_low ?? 0));
  avoid.sort((a, b) => (a.stats.ratio_ci_high ?? 1) - (b.stats.ratio_ci_high ?? 1));
  return [...boost, ...avoid];
}

/** Plain-words reading of the held-out check stored on a pattern build. */
export function describeHoldout(h: Record<string, number | null> | undefined): string {
  if (!h || h.boost_lift == null || h.base_rate == null) return "Not enough held-out data yet.";
  const lift = h.boost_lift;
  const verdict = lift >= 1.2 ? "the patterns carry real signal" : lift > 1 ? "weak signal" : "no signal";
  return (
    `On creators the patterns were not mined from, posts matching a boost pattern broke out ` +
    `${formatShare(h.boost_precision)} of the time versus ${formatShare(h.base_rate)} overall ` +
    `(${lift.toFixed(2)}x): ${verdict}. ${formatShare(h.replication)} of patterns held up.`
  );
}

/** ISO cut-offs the admin page filters on (kept out of the component, which must render purely). */
export function timeWindows(now: number = Date.now()) {
  return {
    expiringBefore: new Date(now + 3 * 86400_000).toISOString(),
    weekAgo: new Date(now - 7 * 86400_000).toISOString(),
    dayAgoMs: now - 86400_000,
  };
}
