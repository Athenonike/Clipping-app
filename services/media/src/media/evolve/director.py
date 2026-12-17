"""The creative director: invents genuinely different videos from one source, then breeds the survivors.

It writes concepts in the edit language of `spec.Concept`, which the compositor renders without a human.
Generation 0 asks for a spread of distinct strategies; later generations mutate survivors using the audience
panel's second-by-second feedback, cross the best pairs, and add a few wild cards so the search doesn't
collapse onto one idea.
"""

from __future__ import annotations

import json
import os
import tempfile
from typing import Any

from pydantic import BaseModel

from ..analysis.ffmpeg import run
from .llm import Claude, image_block
from .spec import Concept, ConceptBatch, SourceMap

DIRECTOR_MODEL = "claude-opus-5-5"

SYSTEM = """You are the creative director of a short-form video studio. From ONE uploaded vertical video you
invent many genuinely different videos for Instagram Reels, TikTok and YouTube Shorts, then improve them
using feedback from a test audience. You think like the best short-form editors: the first frame and first
second decide everything, every second must earn the next, and the strongest videos create a question,
tension or joke immediately and pay it off.

You do not "trim and add a caption". Each concept is a different IDEA for the same material, for example:
- objection reply: open on a real audience objection from the comments, answer it with the footage
- before/after split: the dramatic contrast up front, then how
- result-first / reverse reveal: show the payoff, then rewind to the start
- myth bust or "you're doing it wrong": confident voiceover correcting a common mistake
- speedrun / countdown: the whole routine at 2x with step counters
- meme format: white caption bar on top, deadpan relatable caption, footage as the reaction
- POV or storytime: a relatable scenario in text or voiceover
- rating / reaction: on-screen scores or commentary over the steps
- freeze-frame tension: stop on the awkward middle ("looks silly right now"), make them wait for the payoff
- question hook: a question the viewer wants answered, answered at the end so they stay
Combine and invent beyond these. Vary length (7-30 s), pacing, order, voice, text style and opening.

Edit language rules (your output is rendered automatically, exactly as written):
- timeline is played in order. clip = a span of the source (src_in..src_out, seconds) at a speed (0.5-3),
  zoom (1-2.2) with focus top/center/bottom, optional reverse and freeze_end. still = a held frame (optional
  push_in). card = a full-screen text card (bg black/white/brand, or blur = blurred source frame at src_t).
  split = top/bottom split screen from two source times with labels.
- overlays / voiceover / sfx times are on the FINISHED video's clock (seconds from its start). Compute them
  from your timeline. Keep every overlay readable: at most ~8 words on screen at once, on screen >= 1.2 s.
- voiceover is synthetic narration (a clearly AI voice, about 2.7 words per second). It is NOT the creator.
  Never write it in first person as if it were the creator ("I", "my hair") - write as a narrator or as the
  viewer's inner voice. When you use voiceover, set source_audio to duck or mute.
- The source may have the creator's captions burned into the picture (a band just below the face). If the
  creator's own audio is muted or ducked under voiceover, or clips are reordered so their words no longer
  match, set hide_source_captions = true (the band is blurred).
- Source audio only survives at speeds 0.75-1.6 and not reversed; otherwise that clip is silent.
- Do not invent footage that does not exist, do not imply the creator said something they didn't, never put a
  real person's name or likeness claim in the video (e.g. celebrity lookalikes), and never claim results
  the product can't promise. It is a paid partnership: captions end with #ad.
- Use the exact second ranges from the beat map; don't cut mid-word unless intentional.
"""


def contact_frames(src: SourceMap, tmp: str, step: float = 1.0) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = []
    t = 0.5
    while t < src.duration - 0.2:
        p = os.path.join(tmp, f"d{int(t * 10):04d}.jpg")
        run(
            ["-y", "-ss", f"{t:.2f}", "-i", src.path, "-frames:v", "1", "-vf", "scale=240:-2", "-q:v", "5", p]
        )
        blocks += [{"type": "text", "text": f"t={t:.1f}s"}, image_block(p)]
        t += step
    return blocks


def source_brief(src: SourceMap) -> str:
    beats = "\n".join(f"  {b.start:.1f}-{b.end:.1f}s [{b.role}] {b.what}" for b in src.beats)
    words = " ".join(f"[{w.start:.1f}]{w.text}" for w in src.words)
    shots = ", ".join(f"{s.start:.1f}-{s.end:.1f}" for s in src.shots)
    comments = "\n".join(f"  - {c}" for c in src.comments) or "  (none)"
    return (
        f"SOURCE VIDEO: {src.duration:.1f}s, brand: {src.brand or 'unknown'}\nSummary: {src.summary}\n"
        f"Beats:\n{beats}\nShots: {shots}\nCreator's speech (timed): {words}\n"
        f"Real comments on the original post (objections and questions you can hook on):\n{comments}"
    )


class Director:
    def __init__(
        self, claude: Claude, src: SourceMap, model: str = DIRECTOR_MODEL, effort: str = "high"
    ) -> None:
        self.claude, self.src, self.model, self.effort = claude, src, model, effort
        self._tmp = tempfile.mkdtemp(prefix="director-")
        self._frames = contact_frames(src, self._tmp)
        self._frames[-1] = {**self._frames[-1], "cache_control": {"type": "ephemeral"}}
        self._system = [{"type": "text", "text": SYSTEM}, {"type": "text", "text": source_brief(src)}]

    def _ask(self, stage: str, instruction: str) -> list[Concept]:
        content = [
            {"type": "text", "text": "Frames of the source, one per second:"},
            *self._frames,
            {"type": "text", "text": instruction},
        ]
        batch = self.claude.parse(
            stage=stage,
            model=self.model,
            system=self._system,
            content=content,
            schema=ConceptBatch,
            effort=self.effort,
            max_tokens=48000,
        )
        return batch.concepts

    def invent(self, n: int) -> list[Concept]:
        return self._ask(
            "director.invent",
            (
                f"Invent {n} concepts. Each must be a different core idea (not the same edit with a new "
                f"caption), and together they should span very different formats, lengths, openings and "
                f"tones. Make at least two use voiceover, at least one a split screen, at least one a meme "
                f"layout, and at least two hook directly on a real comment. Give each a vivid name and say "
                f"in `strategy` why a scroller stops and stays."
            ),
        )

    def breed(
        self,
        survivors: list[tuple[Concept, str]],
        n_children: int,
        n_wild: int,
        graveyard: list[tuple[Concept, str]] | None = None,
    ) -> list[Concept]:
        parts = ["SURVIVORS (best first). Each has its full edit and what the test audience said:"]
        for c, fb in survivors:
            parts.append(f"\n### {c.id} - {c.name}\n{json.dumps(_edit_only(c))}\nAUDIENCE:\n{fb}")
        if graveyard:
            parts.append("\nKILLED this round (learn from why they lost; don't repeat these mistakes):")
            for c, fb in graveyard:
                parts.append(f"- {c.id} {c.name} ({c.format}): {fb.splitlines()[0]}")
        parts.append(
            f"\nWrite {n_children + n_wild} new concepts:\n- {n_children} children of the survivors. For "
            f"each child set parents to the parent id(s). Spread them over the survivors, best ones get "
            f"more. Mix two kinds: (a) targeted mutations that fix exactly where and why the audience left "
            f"(look at the retention-by-second and the 'leaves'/'fix' notes) while keeping what worked, and "
            f"(b) crossovers that combine the strongest opening of one survivor with the strongest body or "
            f"payoff of another.\n- {n_wild} wild cards with empty parents: fresh ideas unlike anything "
            f"above, informed by what the audience responded to.\nEvery child must differ from its parent "
            f"in something the audience would notice in the first 3 seconds or in pacing, not only in "
            f"wording."
        )
        return self._ask("director.breed", "\n".join(parts))


def _edit_only(c: Concept) -> dict[str, Any]:
    return c.model_dump(exclude={"parents", "generation", "id", "caption"})


class _Pick(BaseModel):
    concept_id: str
    why_it_survived: str
    post_caption: str


class FinalNotes(BaseModel):
    picks: list[_Pick]


def explain_winners(
    claude: Claude, finalists: list[tuple[Concept, str]], model: str = DIRECTOR_MODEL
) -> FinalNotes:
    text = "\n\n".join(
        f"### {c.id} {c.name} ({c.format})\nstrategy: {c.strategy}\n{fb}" for c, fb in finalists
    )
    return claude.parse(
        stage="director.notes",
        model=model,
        effort="medium",
        max_tokens=8000,
        schema=FinalNotes,
        system="You explain test results to a non-technical founder in plain, short sentences.",
        content=[
            {
                "type": "text",
                "text": (
                    "These videos survived several rounds of a simulated audience test. For each, in 1-2 "
                    "plain sentences, say why it survived (what the audience responded to), honestly "
                    "including its weak "
                    "spot. Also write the post caption (ends with #ad).\n\n" + text
                ),
            }
        ],
    )
