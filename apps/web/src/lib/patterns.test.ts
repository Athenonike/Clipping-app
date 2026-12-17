import { describe, expect, it } from "vitest";
import { describeHoldout, formatInterval, formatRatio, sortPatterns, type PatternRow } from "./patterns";

const row = (id: string, kind: "boost" | "avoid", lo: number, hi: number): PatternRow => ({
  id, niche: null, name: id, description: null, cluster_key: id, viral_ratio: (lo + hi) / 2, example_video_ids: [],
  stats: { kind, ratio_ci_low: lo, ratio_ci_high: hi },
});

describe("pattern display", () => {
  it("formats ratios and intervals", () => {
    expect(formatRatio(2.345)).toBe("2.3x");
    expect(formatRatio(0.456)).toBe("0.46x");
    expect(formatRatio(102.4)).toBe("102x");
    expect(formatRatio(null)).toBe("–");
    expect(formatInterval({ ratio_ci_low: 1.5, ratio_ci_high: 3 })).toBe("1.5x to 3.0x");
  });

  it("puts boost before avoid, strongest first", () => {
    const sorted = sortPatterns([row("a1", "avoid", 0.2, 0.9), row("b1", "boost", 1.2, 2), row("b2", "boost", 2, 4), row("a2", "avoid", 0.1, 0.5)]);
    expect(sorted.map((r) => r.id)).toEqual(["b2", "b1", "a2", "a1"]);
  });

  it("reads the held-out check", () => {
    expect(describeHoldout(undefined)).toMatch(/Not enough/);
    expect(describeHoldout({ boost_lift: 2.1, base_rate: 0.15, boost_precision: 0.32, replication: 1 })).toMatch(/real signal/);
  });
});
