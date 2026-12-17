"""Automated review checklist for a brief set (build plan, workstream 3 "done when").

Mechanical checks only. Whether a hook is actually good is for a human reviewer (the CLI prints the set as
markdown for that) and, in the end, for the model-vs-random test (V5).
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from ..scoring.rubric import MAX_ONSCREEN_WORDS


@dataclass
class Checklist:
    passed: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.failed

    def check(self, name: str, ok: bool, detail: str = "") -> None:
        (self.passed if ok else self.failed).append(name + (f": {detail}" if detail and not ok else ""))


def review(rows: list[dict[str, Any]], *, min_briefs: int = 30, max_briefs: int = 50) -> Checklist:
    """rows: pipeline.batch_rows() output (brief content + variant structure)."""
    c = Checklist()
    n = len(rows)
    c.check(f"{min_briefs}-{max_briefs} briefs", min_briefs <= n <= max_briefs, f"{n} briefs")
    pairs = Counter((r["moment_id"], r["hook_id"]) for r in rows)
    c.check("no two briefs share moment + hook", max(pairs.values(), default=0) <= 1)
    struct = Counter((r["moment_id"], r["opening"], r["format"]) for r in rows)
    dup = [k for k, v in struct.items() if v > 1]
    c.check(
        "every pair differs in source moment, opening or format",
        not dup,
        f"{len(dup)} repeated structures",
    )
    hook_lines = Counter(r["content"]["hook_line"].strip().lower() for r in rows)
    c.check("no repeated hook line", max(hook_lines.values(), default=0) <= 1)
    types = {r["content"]["hook_type"] for r in rows}
    fmts = {r["content"]["format"] for r in rows}
    need_t, need_f = (4, 3) if n >= 30 else (min(4, max(1, n // 8)), min(3, max(1, n // 10)))
    c.check(f"at least {need_t} hook types", len(types) >= need_t, f"{len(types)}")
    c.check(f"at least {need_f} formats", len(fmts) >= need_f, f"{len(fmts)}")
    long_ost = [
        r
        for r in rows
        if any(len(t.split()) > MAX_ONSCREEN_WORDS for t in r["content"].get("on_screen_text", []))
    ]
    c.check(f"on-screen text at most {MAX_ONSCREEN_WORDS} words", not long_ost, f"{len(long_ost)} too long")
    c.check("every brief has a disclosure", all(r["content"].get("disclosure") for r in rows))
    c.check("every brief has a CTA", all(r["content"].get("cta") for r in rows))
    c.check("every brief has a shot list", all(len(r["content"].get("shots", [])) >= 3 for r in rows))
    bad_clip = [
        r for r in rows if r["content"]["source_clip"]["end_s"] <= r["content"]["source_clip"]["start_s"]
    ]
    c.check("source clip timestamps valid", not bad_clip)
    c.check("every brief has an experiment arm", all(r["arm"] for r in rows))
    c.check("every brief has a prediction band", all(r["band"] for r in rows))
    return c


def as_markdown(rows: list[dict[str, Any]]) -> str:
    """The brief set as a readable list for a human reviewer."""
    out = []
    for r in rows:
        b = r["content"]
        clip = b["source_clip"]
        out.append(
            f"### {r['selection_rank']}. [{b['hook_type']} / {b['format']} / {r['opening']}]"
            f" {b['hook_line']}\n"
            f"- arm {r['arm']}, band {r['band']}, predicted lift {r['predicted_lift']:+.2f}\n"
            f"- on screen: {' | '.join(b.get('on_screen_text', []))}\n"
            f"- clip {clip['start_s']:.1f}-{clip['end_s']:.1f}s, target {b.get('target_length_s')}s\n"
            + "".join(f"  {i + 1}. {s['description']}\n" for i, s in enumerate(b["shots"]))
            + f"- caption: {b.get('caption', '')}\n- CTA: {b['cta']}\n"
        )
    return "\n".join(out)
