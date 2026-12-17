import type { CurvePoint } from "@/lib/brand/results";

const fmt = new Intl.NumberFormat("en-US", { notation: "compact" });

/**
 * Cumulative views over time for one post, from its metric snapshots. One series, so no legend; each point
 * has a native tooltip with its time and count, and the table row beside it carries the exact latest value.
 */
export function ViewsSparkline({ points, width = 160, height = 36 }: { points: CurvePoint[]; width?: number; height?: number }) {
  if (points.length < 2) return <span className="text-xs text-neutral-500">{points.length ? "1 snapshot" : "no data yet"}</span>;
  const t0 = Date.parse(points[0]!.t);
  const t1 = Date.parse(points[points.length - 1]!.t);
  const vmax = Math.max(...points.map((p) => p.views), 1);
  const pad = 4;
  const x = (t: string) => pad + ((Date.parse(t) - t0) / Math.max(t1 - t0, 1)) * (width - 2 * pad);
  const y = (v: number) => height - pad - (v / vmax) * (height - 2 * pad);
  const d = points.map((p, i) => `${i ? "L" : "M"}${x(p.t).toFixed(1)},${y(p.views).toFixed(1)}`).join(" ");
  const label = `Views over time: ${points.map((p) => `${p.horizon ?? new Date(p.t).toLocaleString()} ${fmt.format(p.views)}`).join(", ")}`;
  return (
    <svg width={width} height={height} viewBox={`0 0 ${width} ${height}`} role="img" aria-label={label} className="text-[#257de0] dark:text-[#338ced]">
      <line x1={pad} x2={width - pad} y1={height - pad} y2={height - pad} className="stroke-neutral-200 dark:stroke-neutral-700" strokeWidth={1} />
      <path d={d} fill="none" stroke="currentColor" strokeWidth={2} strokeLinejoin="round" strokeLinecap="round" />
      {points.map((p, i) => (
        <g key={i}>
          <circle cx={x(p.t)} cy={y(p.views)} r={8} fill="transparent">
            <title>{`${p.horizon ? p.horizon + " · " : ""}${new Date(p.t).toLocaleString()}: ${fmt.format(p.views)} views`}</title>
          </circle>
          {i === points.length - 1 && <circle cx={x(p.t)} cy={y(p.views)} r={3} fill="currentColor" />}
        </g>
      ))}
    </svg>
  );
}
