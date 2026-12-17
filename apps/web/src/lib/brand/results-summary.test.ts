import { describe, expect, it } from "vitest";
import { byCreator, byHookType, totals, type PostResult } from "./results-summary";

const post = (o: Partial<PostResult>): PostResult => ({
  post_id: crypto.randomUUID(), platform: "tiktok", url: null, posted_at: null, creator_id: "c1", creator_name: "Ana", handle: "ana",
  hook_type: "curiosity", hook_line: "x", views: 0, clicks: 0, installs: 0, trials: 0, earned_cents: 0, ...o,
});

describe("results roll-ups", () => {
  const rows = [
    post({ creator_id: "c1", hook_type: "curiosity", views: 10_000, installs: 20, clicks: 100, earned_cents: 3000 }),
    post({ creator_id: "c1", hook_type: "pov", views: 5_000, installs: 0, earned_cents: 1500 }),
    post({ creator_id: "c2", creator_name: "Ben", handle: null, hook_type: "curiosity", views: 2_000, installs: 10, earned_cents: 1000 }),
  ];

  it("groups by creator, best installs first, with rates", () => {
    const g = byCreator(rows);
    expect(g.map((r) => [r.label, r.posts, r.views, r.installs])).toEqual([["Ana (@ana)", 2, 15_000, 20], ["Ben", 1, 2_000, 10]]);
    expect(g[0]!.installs_per_1k).toBeCloseTo(1.333, 3);
    expect(g[0]!.cost_per_install_cents).toBe(225);
  });

  it("groups by hook type and leaves rates empty without data", () => {
    const g = byHookType(rows);
    expect(g.map((r) => r.key)).toEqual(["curiosity", "pov"]);
    expect(g[1]).toMatchObject({ installs: 0, cost_per_install_cents: null, installs_per_1k: 0 });
    expect(byHookType([post({ hook_type: null })])[0]).toMatchObject({ key: "unknown", installs_per_1k: null });
  });

  it("totals include conversions not tied to a post", () => {
    expect(totals(rows, { clicks: 5, installs: 2, trials: 1 })).toMatchObject({ views: 17_000, installs: 32, clicks: 105, trials: 1, earned_cents: 5500, cost_per_install_cents: 172 });
  });
});
