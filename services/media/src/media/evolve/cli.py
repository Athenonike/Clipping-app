"""media-evolve: evolve creative videos from one upload.

  media-evolve map    SOURCE.mp4 --out map.json [--burned-captions] [--comments comments.txt] [--brand NAME]
  media-evolve run    map.json --out DIR [--generations 3] [--population 12] [--survivors 4] [--budget 25]
  media-evolve render CONCEPT.json map.json --out video.mp4      (render one concept, no API calls)
  media-evolve study  VIDEO.mp4 [--out recipe.json] [--no-labels] (write down every editing choice)
  media-evolve copy   REFERENCE.mp4 map.json --out DIR             (rebuild a real edit on this footage)
  media-evolve niche  map.json --out profile.json                  (name the niche + hashtags to search)
  media-evolve refs   POSTS.json profile.json --out refs.json [--top 8]  (rank breakouts, keep rebuildable)

Needs ANTHROPIC_API_KEY for map/run. For a natural voiceover set KOKORO_MODEL / KOKORO_VOICES (see voice.py).
"""

from __future__ import annotations

import argparse
import json
import os
import sys

from .llm import Claude, Ledger
from .spec import Concept, SourceMap, repair


def _read(path: str) -> str:
    with open(path) as fh:
        return fh.read()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="media-evolve")
    sub = ap.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("map")
    m.add_argument("source")
    m.add_argument("--out", required=True)
    m.add_argument("--burned-captions", action="store_true")
    m.add_argument("--comments", help="text file, one comment per line")
    m.add_argument("--brand", default="")
    r = sub.add_parser("run")
    r.add_argument("map")
    r.add_argument("--out", required=True)
    r.add_argument("--generations", type=int, default=3)
    r.add_argument("--population", type=int, default=12)
    r.add_argument("--survivors", type=int, default=4)
    r.add_argument("--wild", type=int, default=2)
    r.add_argument("--finalists", type=int, default=5)
    r.add_argument("--budget", type=float, default=25.0, help="stop when Claude spend reaches this many USD")
    r.add_argument("--seed", help="JSON list of concepts to use as generation 0 instead of inventing")
    r.add_argument(
        "--feedback", help="text file: the creator's reactions to earlier edits, passed to the director"
    )
    st = sub.add_parser("study")
    st.add_argument("video")
    st.add_argument("--out")
    st.add_argument("--no-labels", action="store_true", help="measure only, no Claude call")
    cp = sub.add_parser("copy")
    cp.add_argument("reference", nargs="+", help="one or more reference videos")
    cp.add_argument("map")
    cp.add_argument("--out", required=True)
    cp.add_argument("--tries", type=int, default=2)
    cp.add_argument("--budget", type=float, default=10.0)
    ni = sub.add_parser("niche")
    ni.add_argument("map")
    ni.add_argument("--out", required=True)
    rf = sub.add_parser("refs")
    rf.add_argument("posts", help="JSON list of scraped posts (Apify Instagram scraper export)")
    rf.add_argument("profile")
    rf.add_argument("--out", required=True)
    rf.add_argument("--top", type=int, default=8)
    o = sub.add_parser("render")
    o.add_argument("concept")
    o.add_argument("map")
    o.add_argument("--out", required=True)
    a = ap.parse_args(argv)

    if a.cmd == "render":
        from . import compose

        src = SourceMap.model_validate_json(_read(a.map))
        c = repair(Concept.model_validate_json(_read(a.concept)), src)
        pb = compose.render(c, src, a.out, a.out + ".work")
        compose.cleanup(a.out + ".work")
        print(pb.describe())
        return 0

    if a.cmd == "study" and a.no_labels:
        from .study import measure

        rec = measure(a.video)
        if a.out:
            with open(a.out, "w") as fh:
                fh.write(rec.model_dump_json(indent=1))
        print(rec.summary())
        return 0

    claude = Claude(
        Ledger(budget_usd=getattr(a, "budget", 25.0)), api_key=os.environ.get("ANTHROPIC_API_KEY")
    )
    if a.cmd == "study":
        from .study import study

        rec = study(a.video, claude)
        if a.out:
            with open(a.out, "w") as fh:
                fh.write(rec.model_dump_json(indent=1))
        print(rec.summary())
        print(f"Claude spend ${claude.ledger.cost_usd:.2f}")
        return 0
    if a.cmd == "niche":
        from .niche import profile

        prof = profile(claude, SourceMap.model_validate_json(_read(a.map)))
        with open(a.out, "w") as fh:
            fh.write(prof.model_dump_json(indent=1))
        print(prof.model_dump_json(indent=1))
        print(f"Claude spend ${claude.ledger.cost_usd:.3f}")
        return 0
    if a.cmd == "refs":
        from .niche import NicheProfile, load_candidates, rank, shortlist

        prof = NicheProfile.model_validate_json(_read(a.profile))
        ranked = rank(load_candidates(json.loads(_read(a.posts))))
        chosen = shortlist(claude, prof, ranked, n=a.top)
        found = [c.model_dump() | {"why": why} for c, why in chosen]
        with open(a.out, "w") as fh:
            json.dump(found, fh, indent=1)
        for i, row in enumerate(found, 1):
            print(
                f"{i}. @{row['owner']} {row['plays']:,} plays ({row['breakout']}x) {row['url']}  {row['why']}"
            )
        print(f"{len(ranked)} posts ranked; Claude spend ${claude.ledger.cost_usd:.3f}")
        return 0
    if a.cmd == "copy":
        from .copyedit import copy_edit

        src = SourceMap.model_validate_json(_read(a.map))
        for ref in a.reference:
            res = copy_edit(claude, src, ref, a.out, tries=a.tries, log=lambda s: print(s, flush=True))
            print(f"{ref}: {res.video} fidelity {res.fidelity.score} glitches {res.glitches or 'none'}")
        print(f"Claude spend ${claude.ledger.cost_usd:.2f}")
        return 0
    if a.cmd == "map":
        from .sourcemap import build

        comments = [ln.strip() for ln in _read(a.comments).splitlines() if ln.strip()] if a.comments else []
        sm = build(a.source, claude, burned_captions=a.burned_captions, comments=comments, brand=a.brand)
        with open(a.out, "w") as fh:
            fh.write(sm.model_dump_json(indent=1))
        print(
            f"mapped {sm.duration:.1f}s, {len(sm.words)} caption chunks, {len(sm.beats)} beats, "
            f"${claude.ledger.cost_usd:.3f}"
        )
        return 0

    from .evolve import evolve, finalize

    src = SourceMap.model_validate_json(_read(a.map))
    seed = [Concept.model_validate(x) for x in json.loads(_read(a.seed))] if a.seed else None
    run = evolve(
        claude,
        src,
        a.out,
        generations=a.generations,
        population=a.population,
        survivors=a.survivors,
        wild=a.wild,
        seed=seed,
        feedback=_read(a.feedback) if a.feedback else "",
        log=lambda s: print(s, flush=True),
    )
    picks = finalize(claude, run, a.finalists)
    print(json.dumps(picks, indent=1))
    print(
        f"total Claude spend ${claude.ledger.cost_usd:.2f} over {claude.ledger.calls} calls: "
        f"{ {k: round(v, 2) for k, v in claude.ledger.by_stage.items()} }"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
