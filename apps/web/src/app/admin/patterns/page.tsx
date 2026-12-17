import Link from "next/link";
import { Shell } from "@/components/shell";
import { requireRole } from "@/lib/auth";
import { describeHoldout, formatInterval, formatRatio, formatShare, sortPatterns, timeWindows, type PatternRow } from "@/lib/patterns";
import { createClient } from "@/lib/supabase/server";

// Pattern library (virality brief V2): what is over- and under-represented in creators' breakout posts
// compared with the same creators' normal posts. Built weekly by the media service's build.patterns job.

type Example = { id: string; title: string | null; caption: string | null; url: string | null; view_ratio: number | null; purged_at: string | null };
type Build = { id: string; built_at: string; summary: { corpus?: Record<string, number>; scopes?: Record<string, Record<string, unknown>> } };

export default async function PatternsPage({ searchParams }: { searchParams: Promise<{ niche?: string }> }) {
  const user = await requireRole("admin");
  const { niche } = await searchParams;
  const supabase = await createClient();

  const count = async (build: (q: ReturnType<typeof base>) => ReturnType<typeof base>) => {
    const { count: n } = await build(base());
    return n ?? 0;
  };
  const base = () => supabase.from("public_videos").select("id", { count: "exact", head: true });
  const { expiringBefore: soon, weekAgo, dayAgoMs: dayAgo } = timeWindows();

  const [total, viral, normal, purged, expiring, buildRes, patRes, callsRes] = await Promise.all([
    count((q) => q),
    count((q) => q.eq("is_viral", true)),
    count((q) => q.eq("is_viral", false)),
    count((q) => q.not("purged_at", "is", null)),
    count((q) => q.is("purged_at", null).lt("raw_expires_at", soon)),
    supabase.from("pattern_builds").select("id, built_at, summary").order("built_at", { ascending: false }).limit(1),
    supabase.from("patterns").select("id, niche, name, description, cluster_key, viral_ratio, example_video_ids, stats").eq("active", true),
    supabase.from("corpus_api_calls").select("platform, op, key, units, called_at").gte("called_at", weekAgo).limit(5000),
  ]);

  const build = (buildRes.data?.[0] ?? null) as Build | null;
  const all = (patRes.data ?? []) as PatternRow[];
  const niches = Array.from(new Set(all.map((p) => p.niche ?? "all"))).sort();
  const scope = niche && niches.includes(niche) ? niche : "all";
  const patterns = sortPatterns(all.filter((p) => (p.niche ?? "all") === scope));
  const exampleIds = patterns.flatMap((p) => p.example_video_ids);
  const { data: exData } = exampleIds.length
    ? await supabase.from("public_videos").select("id, title, caption, url, view_ratio, purged_at").in("id", exampleIds)
    : { data: [] };
  const examples = new Map(((exData ?? []) as Example[]).map((e) => [e.id, e]));

  const calls = callsRes.data ?? [];
  const hashtags = new Set(calls.filter((c) => c.platform === "instagram" && c.op === "hashtag_search").map((c) => c.key));
  const ytUnits = calls.filter((c) => c.platform === "youtube" && Date.parse(c.called_at) > dayAgo).reduce((s, c) => s + c.units, 0);
  const holdout = build?.summary.scopes?.[scope]?.holdout as Record<string, number | null> | undefined;
  const skipped = build?.summary.scopes?.[scope]?.skipped as string | undefined;

  return (
    <Shell user={user} title="Pattern library">
      <section className="card grid grid-cols-2 gap-4 text-sm sm:grid-cols-4">
        <Stat label="Public videos" value={total} />
        <Stat label="Breakout (≥2x own median)" value={viral} />
        <Stat label="Normal (≤1.25x)" value={normal} />
        <Stat label="Raw data purged" value={purged} />
        <Stat label="Expiring in 3 days" value={expiring} />
        <Stat label="YouTube units, last 24 h" value={ytUnits} />
        <Stat label="Hashtags used this week" value={`${hashtags.size} / 30`} />
        <Stat label="Last build" value={build ? new Date(build.built_at).toLocaleDateString() : "never"} />
      </section>

      <section className="card flex flex-col gap-2 text-sm">
        <h2 className="font-medium">Does it hold up on new creators?</h2>
        <p>{skipped ? `Not built for this niche: ${skipped}.` : describeHoldout(holdout)}</p>
        <p className="text-neutral-500">
          Patterns are mined on 80% of creators and checked on the other 20%, five times over. A pattern describes
          what breakout posts tend to have in common; it does not guarantee views.
        </p>
      </section>

      <nav className="flex flex-wrap gap-2 text-sm">
        {niches.map((n) => (
          <Link key={n} href={n === "all" ? "/admin/patterns" : `/admin/patterns?niche=${encodeURIComponent(n)}`}
            className={`rounded border px-2 py-1 ${n === scope ? "border-neutral-900 dark:border-white" : "border-neutral-300 text-neutral-500 dark:border-neutral-700"}`}>
            {n === "all" ? "All niches" : n.replace(/_/g, " ")}
          </Link>
        ))}
      </nav>

      {patterns.length === 0 ? (
        <p className="card text-sm text-neutral-500">No active patterns{scope === "all" ? "" : " for this niche"} yet.</p>
      ) : (
        patterns.map((p) => (
          <article key={p.id} className="card flex flex-col gap-2 text-sm">
            <div className="flex items-baseline justify-between gap-4">
              <h3 className="font-medium">
                <span className={p.stats.kind === "avoid" ? "text-red-600" : "text-green-700"}>
                  {p.stats.kind === "avoid" ? "Avoid" : "Use"}
                </span>{" "}
                {p.name}
              </h3>
              <span className="whitespace-nowrap font-mono">{formatRatio(p.viral_ratio)}</span>
            </div>
            <p className="text-neutral-600 dark:text-neutral-400">{p.description}</p>
            <p className="text-neutral-500">
              {formatShare(p.stats.share_viral)} of breakout posts vs {formatShare(p.stats.share_normal)} of normal ·
              95% interval {formatInterval(p.stats)} · {p.stats.n_viral} breakout posts from {p.stats.accounts} creators ·{" "}
              <code>{p.cluster_key}</code>
            </p>
            {p.example_video_ids.length > 0 && (
              <ul className="list-disc pl-5">
                {p.example_video_ids.map((id) => {
                  const e = examples.get(id);
                  const label = e?.purged_at ? "(raw data purged)" : (e?.title ?? e?.caption?.split("\n")[0] ?? id);
                  return (
                    <li key={id}>
                      {e?.url && !e.purged_at ? <a href={e.url} target="_blank" rel="noreferrer" className="underline">{label}</a> : label}
                      {e?.view_ratio != null && <span className="text-neutral-500"> · {formatRatio(e.view_ratio)} its creator&apos;s median</span>}
                    </li>
                  );
                })}
              </ul>
            )}
          </article>
        ))
      )}
    </Shell>
  );
}

function Stat({ label, value }: { label: string; value: number | string }) {
  return (
    <div>
      <div className="text-neutral-500">{label}</div>
      <div className="text-lg font-semibold">{value}</div>
    </div>
  );
}
