"""Ask Claude to pick self-contained moments from a sentence-indexed transcript.

The model only chooses sentence ranges and labels them; timestamps always come from our own word timings,
so a model mistake can't produce a clip that starts mid-word or runs past the video.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field

from .segment import MAX_S, MIN_S, EnergyCurve, Moment, Sentence, snap, speech_window

log = logging.getLogger("media.moments.llm")

Kind = Literal[
    "demo_result", "surprising_claim", "before_after", "problem", "how_to", "reaction", "story", "other"
]

SYSTEM = """You pick short-form video moments for a growth team that turns one long product video \
(a demo, founder talk, podcast or tutorial for a consumer app) into many TikTok, Reels and Shorts briefs.

A good moment:
- stands alone: a viewer with no context understands it, so it does not open on "so", "and that's why" or \
a pronoun whose referent came earlier;
- lands one idea: a demo result, a surprising claim, a before/after, a sharp problem statement, a quick \
how-to, a strong reaction or a tiny story;
- has a strong first sentence, because the first 3 seconds decide whether people keep watching;
- lasts 3 to 20 seconds of speech (6 to 15 is best).

Prefer variety: different ideas and different kinds, spread across the video. Never pick two moments that \
overlap. Do not invent content; judge only the transcript and the energy numbers you are given."""


class MomentPick(BaseModel):
    first_sentence: int = Field(description="Index of the sentence the moment starts with.")
    last_sentence: int = Field(description="Index of the sentence the moment ends with (inclusive).")
    kind: Kind
    topic: str = Field(description="What the moment is about, at most 8 words.")
    reason: str = Field(description="One sentence: why this works as a standalone short.")
    hook_strength: int = Field(
        description="1 (weak) to 5 (stops the scroll): how strong the opening line is."
    )


class MomentPicks(BaseModel):
    moments: list[MomentPick]


class PickerClient(Protocol):
    """The slice of the Anthropic client this module uses (lets tests pass a fake)."""

    @property
    def beta(self) -> Any: ...


def build_prompt(sents: Sequence[Sentence], energy: EnergyCurve, k: int, duration: float) -> str:
    lines = [
        f"Video length: {duration:.0f}s. Pick up to {k} moments "
        f"(at least {min(k, 5)} if the material allows).",
        "Sentences as [index] start-end seconds (energy 0-1, from loudness and motion): text",
        "",
    ]
    for s in sents:
        lines.append(
            f"[{s.idx}] {s.start:.1f}-{s.end:.1f}s (energy {energy.mean(s.start, s.end):.2f}): {s.text}"
        )
    return "\n".join(lines)


def pick_with_llm(
    client: PickerClient,
    model: str,
    effort: str,
    sents: Sequence[Sentence],
    energy: EnergyCurve,
    cuts: Sequence[float],
    duration: float,
    k: int,
) -> list[Moment]:
    response = client.beta.messages.parse(
        model=model,
        max_tokens=16000,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        thinking={"type": "adaptive"},
        output_config={"effort": effort},
        system=SYSTEM,
        messages=[{"role": "user", "content": build_prompt(sents, energy, k, duration)}],
        output_format=MomentPicks,
    )
    if response.stop_reason == "refusal":
        raise RuntimeError("moment picker refused the request")
    parsed: MomentPicks | None = response.parsed_output
    if parsed is None:
        raise RuntimeError(f"moment picker returned no parseable output (stop_reason={response.stop_reason})")
    used_model = str(getattr(response, "model", model))
    return to_moments(parsed.moments, sents, energy, cuts, duration, used_model)


def to_moments(
    picks: Sequence[MomentPick],
    sents: Sequence[Sentence],
    energy: EnergyCurve,
    cuts: Sequence[float],
    duration: float,
    model: str,
) -> list[Moment]:
    """Validate the model's picks against real timings: clamp indices, fix lengths, drop overlaps."""
    out: list[Moment] = []
    n = len(sents)
    for rank, p in enumerate(picks):
        i, j = sorted((p.first_sentence, p.last_sentence))
        if i < 0 or j >= n:
            log.info("dropping pick with out-of-range sentences %s-%s", i, j)
            continue
        start, end = speech_window(sents, i, j, duration)
        while end - start > MAX_S and j > i:  # too long: drop trailing sentences
            j -= 1
            start, end = speech_window(sents, i, j, duration)
        while end - start < MIN_S and j + 1 < n and sents[j + 1].end - start <= MAX_S:  # too short: extend
            j += 1
            start, end = speech_window(sents, i, j, duration)
        if not MIN_S <= end - start <= MAX_S:
            # A single sentence longer than MAX_S: keep its first MAX_S seconds.
            if end - start > MAX_S:
                end = start + MAX_S
            else:
                continue
        start, end = snap(start, end, cuts, duration)
        hook = max(1, min(5, p.hook_strength))
        e = energy.mean(start, end)
        out.append(
            Moment(
                start_s=start,
                end_s=end,
                topic=p.topic.strip()[:120] or "Untitled moment",
                reason=p.reason.strip()[:500],
                kind=p.kind,
                # Keep the model's order as the main signal; hook strength and energy break near-ties.
                score=round(1.0 - rank * 0.05 + 0.02 * hook + 0.02 * e, 4),
                energy=e,
                picked_by=model,
                text=" ".join(s.text for s in sents[i : j + 1]),
                meta={"first_sentence": float(i), "last_sentence": float(j), "hook_strength": float(hook)},
            )
        )
    return out
