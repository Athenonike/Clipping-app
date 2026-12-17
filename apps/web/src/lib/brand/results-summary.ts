// Pure roll-ups for the results dashboard: per-post rows in, per-creator and per-hook-type tables out.

export type PostResult = {
  post_id: string;
  platform: string;
  url: string | null;
  posted_at: string | null;
  creator_id: string;
  creator_name: string;
  handle: string | null;
  hook_type: string | null;
  hook_line: string | null;
  views: number;
  clicks: number;
  installs: number;
  trials: number;
  earned_cents: number;
};

export type Rollup = {
  key: string;
  label: string;
  posts: number;
  views: number;
  clicks: number;
  installs: number;
  trials: number;
  earned_cents: number;
  /** Installs per 1,000 views; null with no views. */
  installs_per_1k: number | null;
  /** Creator earnings per install in cents; null with no installs. */
  cost_per_install_cents: number | null;
};

export function rollup(rows: PostResult[], keyOf: (r: PostResult) => string, labelOf: (r: PostResult) => string): Rollup[] {
  const groups = new Map<string, Rollup>();
  for (const r of rows) {
    const key = keyOf(r);
    let g = groups.get(key);
    if (!g) {
      g = { key, label: labelOf(r), posts: 0, views: 0, clicks: 0, installs: 0, trials: 0, earned_cents: 0, installs_per_1k: null, cost_per_install_cents: null };
      groups.set(key, g);
    }
    g.posts += 1;
    g.views += r.views;
    g.clicks += r.clicks;
    g.installs += r.installs;
    g.trials += r.trials;
    g.earned_cents += r.earned_cents;
  }
  return [...groups.values()]
    .map(withRates)
    .sort((a, b) => b.installs - a.installs || b.views - a.views || a.label.localeCompare(b.label));
}

export function withRates<T extends Omit<Rollup, "key" | "label" | "posts">>(g: T): T {
  return {
    ...g,
    installs_per_1k: g.views > 0 ? (g.installs * 1000) / g.views : null,
    cost_per_install_cents: g.installs > 0 ? Math.round(g.earned_cents / g.installs) : null,
  };
}

export const byCreator = (rows: PostResult[]) => rollup(rows, (r) => r.creator_id, (r) => r.handle ? `${r.creator_name} (@${r.handle})` : r.creator_name);
export const byHookType = (rows: PostResult[]) => rollup(rows, (r) => r.hook_type ?? "unknown", (r) => (r.hook_type ?? "unknown").replace(/_/g, " "));

export function totals(rows: PostResult[], extra: { clicks: number; installs: number; trials: number } = { clicks: 0, installs: 0, trials: 0 }) {
  const t = rows.reduce(
    (a, r) => ({ views: a.views + r.views, clicks: a.clicks + r.clicks, installs: a.installs + r.installs, trials: a.trials + r.trials, earned_cents: a.earned_cents + r.earned_cents }),
    { views: 0, clicks: 0, installs: 0, trials: 0, earned_cents: 0 },
  );
  return withRates({ ...t, clicks: t.clicks + extra.clicks, installs: t.installs + extra.installs, trials: t.trials + extra.trials, installs_per_1k: null, cost_per_install_cents: null });
}

export const fmtInt = (n: number) => new Intl.NumberFormat("en-US").format(n);
export const fmtRate = (n: number | null, digits = 2) => (n === null ? "–" : n.toFixed(digits));
