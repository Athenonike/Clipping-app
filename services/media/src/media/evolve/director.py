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
from .spec import Concept, ConceptBatch, CopyConcept, SourceMap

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

Craft bar: the result must look like a professional editor cut it. Anything that reads as a glitch kills a
video, however clever the idea: dead air, flashing or mismatched captions, jumpy speed ramps, awkward freezes,
cuts in the middle of a word, text that flashes by too fast to read, two texts on top of each other. Every
render is machine-checked for these and penalised. Creativity comes from the IDEA, the ORDER, the OPENING and
the WRITING, not from effects.

What the top Reels in this niche do (Dec 2026 study of the most-played #middlepart / #menshairstyle Reels,
2.9M-15.6M plays each):
- They are short: most run 11-29 s. Aim for 15-25 s; only go longer if every second teaches something.
- The finished hair is the hook. The best ones open on the result (or a hard before/after) in the first
  second, then show how. Never open on setup, a logo or a slow card.
- One idea per video, said in one plain line ("Same haircut, different energy", "No more fades, get a flow
  cut", "How to style flat, straight hair"). The on-screen hook is that line, not a paragraph.
- Steps are named, short and concrete: product + action ("sea salt spray as a base", "a touch of pomade").
  Numbered steps read as a saveable guide; saves and shares come from "show this to your barber" value.
- Most of the biggest ones are wordless reveals set to a trending song. Ours keeps the creator's voice, so
  pace it like those: cut every 1-3 s on a new angle or a visible change in the hair.
- Plain, confident text: white or black blocks, one or two lines, readable at a glance. No clutter.

What separated hits from flops when the same creators' Shorts were compared frame by frame (weak evidence,
but free to follow):
- Frame 1 is real footage of the creator or the hair. Never open on a title card, black or blurred: put the
  hook line over the first shot instead (a leading card is converted automatically).
- A stranger must get the premise by 2 s, muted or not: first shot + first line, or a hook of 10 words or
  fewer, framed around the viewer ("If your straight hair won't hold a middle part...").
- Start the speech at the start of a sentence, never mid-clause. End on a finished sentence.
- A concrete payoff (the finished look, a verdict, a twist line) lands in the final quarter, with at most a
  few seconds after it. Product mentions and any ask come after the payoff, never as the payoff.
- Cut breaths and filler; alternate 1.0 / 1.15 punch-ins to hide jump cuts. Don't chase a cut count.
- Let the ending land: the last clip is a whole closing line over the finished look. Never end the instant a
  word ends; a short hold and fade are added automatically, so don't fake one with a card.
- Numbered steps on screen when it is a list ("1. sea salt spray"), strongest item last.

Edit language rules (your output is rendered automatically, exactly as written):
- timeline is played in order. clip = a span of the source (src_in..src_out, seconds) at speed 1.0-1.5
  (speech stays natural, pitch kept), zoom 1.0-1.4 (a punch-in) with focus top/center/bottom, optional
  freeze_end up to 0.5 s. still = a held frame up to 0.8 s (optional push_in). card = full-screen text up to
  1.2 s: bg=blur plays the source live and blurred behind the text, with its sound (preferred: no dead air);
  black/white/brand cards are silent. split = top/bottom split screen from two source times with labels.
- Cut on sentence or phrase boundaries from the timed speech. Cuts are snapped to the nearest gap between
  words. Jump cuts that drop pauses and filler are good; every second should carry speech or a payoff.
- The creator's own speech is the soundtrack. The source has the creator's captions burned into the picture,
  so the audio must be the creator's real words in order within each clip; narration (voiceover) is only
  allowed over silent cards (it is dropped elsewhere). Voiceover is a clearly synthetic narrator, never the
  creator, never first person as the creator.
- overlays / sfx times are on the FINISHED video's clock (seconds from its start). Compute them from your
  timeline. Overlays: at most ~7 words, on screen at least 1.2 s and long enough to read (~3 words/s), never
  two at once in the same position, positions top/upper/lower/bottom (the face is in the middle; the burned
  captions sit just below the face). Use few overlays: one strong hook line beats five labels.
- Sound effects are subtle accents on cuts (whoosh, pop, ding, hit); at most one every couple of seconds.
- Do not invent footage that does not exist, do not imply the creator said something they didn't, never put a
  real person's name or likeness claim in the video (e.g. celebrity lookalikes), and never claim results
  the product can't promise. It is a paid partnership: captions end with #ad.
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
    sentences = ", ".join(f"{a:.2f}-{b:.2f}" for a, b in src.sentences) or "(not mapped)"
    comments = "\n".join(f"  - {c}" for c in src.comments) or "  (none)"
    return (
        f"SOURCE VIDEO: {src.duration:.1f}s, brand: {src.brand or 'unknown'}\nSummary: {src.summary}\n"
        f"Beats:\n{beats}\nShots: {shots}\nCreator's speech (timed): {words}\n"
        f"Sentence spans (cut clips on these; clips are pulled out to whole sentences): {sentences}\n"
        f"Real comments on the original post (objections and questions you can hook on):\n{comments}"
    )


class Director:
    def __init__(
        self,
        claude: Claude,
        src: SourceMap,
        model: str = DIRECTOR_MODEL,
        effort: str = "high",
        feedback: str = "",
    ) -> None:
        self.claude, self.src, self.model, self.effort = claude, src, model, effort
        self._tmp = tempfile.mkdtemp(prefix="director-")
        self._frames = contact_frames(src, self._tmp)
        self._frames[-1] = {**self._frames[-1], "cache_control": {"type": "ephemeral"}}
        self._system = [{"type": "text", "text": SYSTEM}, {"type": "text", "text": source_brief(src)}]
        if feedback:
            # Real reactions from the creator outrank the simulated panel: build on what they liked.
            self._system.append(
                {
                    "type": "text",
                    "text": f"The creator's own feedback on earlier edits (follow it):\n{feedback}",
                }
            )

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
                f"tones. Include at least one split screen, one meme layout, and two that hook directly on "
                f"a real comment. Give each a vivid name and say "
                f"in `strategy` why a scroller stops and stays."
            ),
        )

    def imitate(self, recipe: str, name: str, retry_notes: str = "") -> Concept:
        """Rebuild a measured reference edit beat for beat on this source footage."""
        instruction = (
            f"REFERENCE EDIT ({name}), measured from a real viral video:\n{recipe}\n\n"
            "Rebuild this exact edit on the source footage. Write ONE concept that copies the reference's "
            "craft as closely as the footage allows, the way a junior editor copies a senior's cut:\n"
            "- Same structure, beat by beat: one segment per reference shot where possible, each lasting "
            "about the same time (within ~15%), doing the same job (hook, step, payoff...). Pick the source "
            "moment that best does that job. Same total length (within ~10%).\n"
            "- Same on-screen titles: same timing, same vertical position (`y` = the reference y), same "
            "size (`size` = the reference size in px), same look (dark text on a light box -> "
            "style label; plain bold white capitals with only a soft shadow -> clean, and wrap the words the "
            "reference highlights in colour in *asterisks* so they render red; white capitals with a thick "
            "black outline -> hook; a huge number -> big_number; light text without a box -> subtitle). "
            "Keep the reference's wording pattern but make the words true for this footage "
            '("POV: ..." stays a POV line, a countdown stays a countdown).\n'
            "- Skip the reference's speech subtitles: this footage already has its own burned in.\n"
            "- Same opening move and same ending (it ends the way the reference ends).\n"
            "- Where the footage can't do something (e.g. a screen recording or a second person), say so in "
            "`strategy` and use the closest honest substitute.\n"
            "Set name to 'Copy of <reference name>' and strategy = the reference's structure in one line "
            "plus what you had to change. For every title set y and size from the reference."
        )
        if retry_notes:
            instruction += f"\n\nYour previous copy missed the reference here; fix these:\n{retry_notes}"
        content = [
            {"type": "text", "text": "Frames of the source, one per second:"},
            *self._frames,
            {"type": "text", "text": instruction},
        ]
        copy = self.claude.parse(
            stage="director.imitate",
            model=self.model,
            system=self._system,
            content=content,
            schema=CopyConcept,
            effort=self.effort,
            max_tokens=32000,
        )
        return copy.to_concept()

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
