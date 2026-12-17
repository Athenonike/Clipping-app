"""The tournament: invent -> render -> audience panel -> kill the losers -> breed the winners -> repeat.

State is written to `<out>/state.json` after every generation, so a run can be inspected (and its numbers
quoted) while it goes. The original upload is judged once as a control, so every score has an anchor.
"""

from __future__ import annotations

import json
import os
import shutil
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

from . import compose, panel, qc
from .director import Director, explain_winners
from .llm import BudgetExceeded, Claude
from .spec import Clip, Concept, SourceMap, repair


@dataclass
class Entry:
    concept: Concept
    video: str = ""
    cover: str = ""
    verdict: panel.Verdict | None = None
    playback: str = ""
    error: str = ""
    qc: list[str] = field(default_factory=list)

    def feedback(self) -> str:
        fb = self.verdict.feedback() if self.verdict else ""
        if self.qc:
            fb += "\nGLITCH CHECK FAILED (each costs fitness; never repeat): " + "; ".join(self.qc)
        return fb

    @property
    def fitness(self) -> float:
        return self.verdict.fitness if self.verdict else -1.0


@dataclass
class Run:
    src: SourceMap
    out: str
    entries: dict[str, Entry] = field(default_factory=dict)
    generations: list[list[str]] = field(default_factory=list)
    control: Entry | None = None
    log: Callable[[str], None] = print

    def ranked(self) -> list[Entry]:
        return sorted((e for e in self.entries.values() if e.verdict), key=lambda e: e.fitness, reverse=True)


def _evaluate(claude: Claude, run: Run, c: Concept) -> Entry:
    e = Entry(concept=c)
    vid_dir = os.path.join(run.out, "videos")
    os.makedirs(vid_dir, exist_ok=True)
    work = os.path.join(run.out, "work", c.id)
    try:
        e.video = os.path.join(vid_dir, f"{c.id}.mp4")
        pb = compose.render(c, run.src, e.video, work)
        e.cover = os.path.join(vid_dir, f"{c.id}.jpg")
        compose.cover(e.video, e.cover)
        e.playback = pb.describe()
        e.qc = qc.check(e.video, c, pb.duration)
        frames = compose.frames_for_panel(e.video, pb.duration, os.path.join(work, "panel"))
        e.verdict = panel.judge(claude, c.id, frames, pb)
        if e.qc:
            e.verdict.fitness = max(0.0, e.verdict.fitness - qc.PENALTY * len(e.qc))
    except BudgetExceeded:
        raise
    except Exception as exc:  # noqa: BLE001 - a broken concept dies, the run goes on
        e.error = f"{type(exc).__name__}: {exc}"[:1500]
    finally:
        compose.cleanup(work)
    return e


def _evaluate_all(claude: Claude, run: Run, concepts: list[Concept], workers: int = 3) -> list[Entry]:
    with ThreadPoolExecutor(max_workers=workers) as pool:
        entries = list(pool.map(lambda c: _evaluate(claude, run, c), concepts))
    for e in entries:
        run.entries[e.concept.id] = e
        status = e.verdict.summary() if e.verdict else f"FAILED {e.error[:200]}"
        if e.qc:
            status += f" | glitches: {'; '.join(e.qc)}"
        run.log(f"  {e.concept.id} {e.concept.name!r} [{e.concept.format}]: {status}")
    return entries


def _label(concepts: list[Concept], gen: int, src: SourceMap) -> list[Concept]:
    out = []
    for i, c in enumerate(concepts, 1):
        c = repair(c, src)
        c.id, c.generation = f"g{gen}-{i:02d}", gen
        out.append(c)
    return out


def evolve(
    claude: Claude,
    src: SourceMap,
    out: str,
    *,
    generations: int = 3,
    population: int = 12,
    survivors: int = 4,
    wild: int = 2,
    judge_control: bool = True,
    seed: list[Concept] | None = None,
    feedback: str = "",
    log: Callable[[str], None] = print,
) -> Run:
    """`seed` replaces the director's generation-0 ideas (e.g. concepts written by hand or a previous run)."""
    os.makedirs(out, exist_ok=True)
    run = Run(src=src, out=out, log=log)
    if judge_control:
        ctrl = Concept(
            id="control",
            name="Original upload",
            strategy="The original Reel, unedited.",
            format="original",
            hook="original",
            timeline=[Clip(src_in=0, src_out=src.duration)],
        )
        log("Judging the original upload as the control...")
        run.control = _evaluate(claude, run, ctrl)
        log(f"  control: {run.control.verdict.summary() if run.control.verdict else run.control.error}")
    director = Director(claude, src, feedback=feedback)
    t0 = time.time()
    try:
        log(
            f"Generation 0: {'seeded' if seed else 'inventing'} {len(seed) if seed else population} "
            f"concepts..."
        )
        concepts = _label(list(seed) if seed else director.invent(population), 0, src)
        _evaluate_all(claude, run, concepts)
        run.generations.append([c.id for c in concepts])
        save(run, claude)
        for gen in range(1, generations + 1):
            ranked = run.ranked()
            keep = ranked[:survivors]
            dead = [e for e in ranked[survivors:] if e.concept.id in run.generations[-1]]
            log(f"Generation {gen}: survivors {[e.concept.id for e in keep]}; breeding...")
            children = director.breed(
                [(e.concept, e.feedback()) for e in keep if e.verdict],
                n_children=population - wild,
                n_wild=wild,
                graveyard=[(e.concept, e.feedback()) for e in dead if e.verdict][:8],
            )
            children = _label(children, gen, src)
            _evaluate_all(claude, run, children)
            run.generations.append([c.id for c in children])
            save(run, claude)
    except BudgetExceeded as exc:
        log(f"Stopped early: budget reached ({exc}).")
    log(f"Done in {time.time() - t0:.0f}s, ${claude.ledger.cost_usd:.2f} spent.")
    save(run, claude)
    return run


def finalize(claude: Claude, run: Run, n: int = 5) -> list[dict[str, Any]]:
    top = run.ranked()[:n]
    notes = {}
    try:
        fn = explain_winners(claude, [(e.concept, e.feedback()) for e in top if e.verdict])
        notes = {p.concept_id: p for p in fn.picks}
    except Exception as exc:  # noqa: BLE001 - notes are nice to have
        run.log(f"notes failed: {exc}")
    final_dir = os.path.join(run.out, "final")
    os.makedirs(final_dir, exist_ok=True)
    picks = []
    for rank, e in enumerate(top, 1):
        stem = f"{rank:02d}-{e.concept.id}-{_slug(e.concept.name)}"
        shutil.copy(e.video, os.path.join(final_dir, stem + ".mp4"))
        shutil.copy(e.cover, os.path.join(final_dir, stem + ".jpg"))
        p = notes.get(e.concept.id)
        picks.append(
            {
                "rank": rank,
                "file": stem + ".mp4",
                "id": e.concept.id,
                "name": e.concept.name,
                "format": e.concept.format,
                "strategy": e.concept.strategy,
                "lineage": lineage(run, e.concept.id),
                "summary": e.verdict.summary() if e.verdict else "",
                "why": p.why_it_survived if p else "",
                "caption": p.post_caption if p else e.concept.caption,
            }
        )
    with open(os.path.join(final_dir, "picks.json"), "w") as fh:
        json.dump(picks, fh, indent=2)
    return picks


def lineage(run: Run, cid: str) -> list[str]:
    chain, seen = [cid], {cid}
    cur = run.entries.get(cid)
    while cur and cur.concept.parents:
        p = cur.concept.parents[0]
        if p in seen or p not in run.entries:
            break
        chain.append(p)
        seen.add(p)
        cur = run.entries[p]
    return chain


def _slug(s: str) -> str:
    return "".join(ch if ch.isalnum() else "-" for ch in s.lower()).strip("-")[:40] or "video"


def save(run: Run, claude: Claude) -> None:
    def ent(e: Entry) -> dict[str, Any]:
        v = e.verdict
        return {
            "concept": e.concept.model_dump(),
            "video": os.path.relpath(e.video, run.out) if e.video else "",
            "error": e.error,
            "qc": e.qc,
            "playback": e.playback,
            "verdict": None
            if not v
            else {
                "fitness": v.fitness,
                "hold3": v.hold3,
                "completion": v.completion,
                "avg_watch_frac": v.avg_watch_frac,
                "engagement": v.engagement,
                "curve": v.curve,
                "errors": v.errors,
                "views": {k: x.model_dump() for k, x in v.views.items()},
            },
        }

    state = {
        "source": run.src.model_dump(),
        "generations": run.generations,
        "control": ent(run.control) if run.control else None,
        "entries": {k: ent(e) for k, e in run.entries.items()},
        "cost_usd": claude.ledger.cost_usd,
        "cost_by_stage": claude.ledger.by_stage,
        "calls": claude.ledger.calls,
    }
    with open(os.path.join(run.out, "state.json"), "w") as fh:
        json.dump(state, fh, indent=1)
