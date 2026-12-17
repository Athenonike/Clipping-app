"""Simulated audience: a panel of distinct viewers who each *watch* a render (frames + what is heard and
shown,
second by second) and say, second by second, how likely they are to still be watching, and what they would do.

This is a judge, not ground truth. It has not been validated against real retention data; the companion
"watch and learn" work tests whether a judge like this can tell real hits from flops. Until it passes, treat
its scores as an informed opinion used to steer search, never as a prediction of views.

Cost control: the frames and the playback script form one cached prefix shared by every persona, so after
the first persona the images bill at the cache-read rate.
"""

from __future__ import annotations

import math
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, Field

from .compose import Playback
from .llm import Claude, image_block

PANEL_MODEL = "claude-sonnet-5-5"


@dataclass(frozen=True)
class Persona:
    key: str
    who: str


PERSONAS: list[Persona] = [
    Persona(
        "target_straight",
        "Jake, 17, has straight fine hair that goes flat; has tried a middle part and hated "
        "it. Watches some grooming content but is quick to call out fake or AI-looking stuff.",
    ),
    Persona(
        "coarse_curly",
        "Marcus, 24, thick coarse wavy hair, gym and grooming feed. Skeptical any tutorial "
        "applies to his hair type.",
    ),
    Persona(
        "meme_scroller",
        "Sam, 21, college, scrolls Reels for memes and jokes, zero interest in hair tutorials; "
        "swipes anything that looks like an ad within a second unless it's funny or weird.",
    ),
    Persona(
        "gf_sharer",
        "Priya, 23, scrolls for entertainment; sends videos to her boyfriend and group chat when "
        "something is funny, relatable or 'he needs this'.",
    ),
    Persona(
        "ad_skeptic",
        "Dan, 34, hates sponsored content and influencer product pushes; swipes the moment he "
        "smells a sales pitch, but respects genuinely useful or clever stuff.",
    ),
    Persona(
        "looksmaxxer",
        "Leo, 19, hair-obsessed, knows sea salt spray, clay, pomade, 'flow' styles; comments "
        "with technical questions; saves good tutorials.",
    ),
    Persona(
        "low_attention",
        "Chris, 28, tired after work, thumb on autopilot, sees 200 videos a session; only "
        "stops for strong visual contrast, a surprising first frame, or instant payoff.",
    ),
    Persona(
        "trend_teen",
        "Tyler, 15, TikTok native who also uses Reels; loves trends, edits, fast cuts and memes; "
        "bored by slow talking-head intros.",
    ),
]

SYSTEM = """You simulate one real person scrolling Instagram Reels on their phone. A video appears in their
feed
among hundreds of others. You are given its frames with timestamps (four per second for the first three
seconds,
then one per second) and a script of exactly what is heard and shown when.

Report this person's honest moment-to-moment behaviour. Be realistic, not kind:
- On Reels most videos are swiped within 1-2 seconds; typically only 30-60% of viewers are still there at 3 s,
  and far fewer finish anything over 20 s unless every second earns the next.
- Likes run a few percent of viewers, comments around 0.1-1%, shares and saves well under 1-2% except for
  standout videos. Give probabilities on that scale.
- You judge only what you see and hear. You do not know who made it or why. Brand pushes, robotic voices,
  unreadable text, slow intros, confusing edits and things that feel AI-made or fake cost attention.
- Things that earn attention: a striking first frame, a question or claim that creates a gap, visible change,
  humour, relatability, controversy you want to weigh in on, fast payoff, a reason to rewatch."""


class PersonaView(BaseModel):
    first_impression: str = Field(
        description="What goes through their head in the first second, in their voice."
    )
    still_watching: list[float] = Field(
        description="Probability (0-1) they are still watching at the END of each whole second: "
        "entry 0 is t=1s, entry 1 is t=2s, and so on up to the video's length. Never increases."
    )
    leave_reason: str = Field(
        description="Where and why they would most likely swipe away, or why they stayed."
    )
    p_like: float
    p_comment: float
    p_share: float
    p_save: float
    p_follow: float
    p_rewatch: float
    comment_they_would_write: str = Field(description="The comment they would post, or empty.")
    best_moment: str
    worst_moment: str
    one_change: str = Field(
        description="The single change that would have kept them longer or made them act."
    )


@dataclass
class Verdict:
    concept_id: str
    duration: float
    views: dict[str, PersonaView] = field(default_factory=dict)
    curve: list[float] = field(default_factory=list)  # mean still-watching at end of each second
    hold3: float = 0.0
    completion: float = 0.0
    avg_watch_frac: float = 0.0
    engagement: float = 0.0
    fitness: float = 0.0
    errors: list[str] = field(default_factory=list)

    def summary(self) -> str:
        return (
            f"fitness {self.fitness:.1f} | still watching at 3s {self.hold3:.0%} | finish "
            f"{self.completion:.0%} | avg watched {self.avg_watch_frac:.0%} | action score "
            f"{self.engagement:.2f}"
        )

    def feedback(self, max_personas: int = 8) -> str:
        """Plain-text digest of what the panel said, for the director's next mutation."""
        lines = [self.summary()]
        if self.curve:
            lines.append("retention by second: " + " ".join(f"{p:.0%}" for p in self.curve))
        for k, v in list(self.views.items())[:max_personas]:
            lines.append(
                f"- {k}: first second: {v.first_impression} | leaves: {v.leave_reason} | "
                f"worst: {v.worst_moment} | fix: {v.one_change}"
            )
        return "\n".join(lines)


def _clean_curve(raw: list[float], n: int) -> list[float]:
    vals = [min(1.0, max(0.0, float(x))) for x in raw[:n]]
    if not vals:
        vals = [0.5]
    while len(vals) < n:  # a short answer means they left: decay the tail
        vals.append(vals[-1] * 0.7)
    out, cur = [], 1.0
    for v in vals:
        cur = min(cur, v)
        out.append(cur)
    return out


def score(views: list[PersonaView], duration: float) -> tuple[list[float], float, float, float, float, float]:
    n = max(1, math.ceil(duration - 0.05))
    curves = [_clean_curve(v.still_watching, n) for v in views]
    mean = [sum(c[i] for c in curves) / len(curves) for i in range(n)]
    hold3 = mean[min(2, n - 1)]
    completion = mean[-1]
    avg_frac = sum(mean) / n
    eng = sum(
        0.2 * v.p_like
        + 1.0 * v.p_comment
        + 1.6 * v.p_share
        + 1.3 * v.p_save
        + 1.0 * v.p_follow
        + 0.4 * v.p_rewatch
        for v in views
    ) / len(views)
    # Fitness 0-100: the swipe decision dominates, then finishing, then watch time, then actions.
    # Actions are scaled so ~0.25 weighted probability (a standout) maxes out the term.
    fitness = 100 * (0.35 * hold3 + 0.25 * completion + 0.15 * avg_frac + 0.25 * min(1.0, eng / 0.25))
    return mean, hold3, completion, avg_frac, eng, fitness


def judge(
    claude: Claude,
    concept_id: str,
    frames: list[tuple[float, str]],
    playback: Playback,
    personas: list[Persona] = PERSONAS,
    model: str = PANEL_MODEL,
) -> Verdict:
    n = max(1, math.ceil(playback.duration - 0.05))
    shared: list[dict[str, Any]] = [
        {"type": "text", "text": f"A video appears in your feed. Length: {playback.duration:.1f} s."}
    ]
    for t, path in frames:
        shared.append({"type": "text", "text": f"t={t:.2f}s"})
        shared.append(image_block(path))
    shared.append({"type": "text", "text": playback.describe(), "cache_control": {"type": "ephemeral"}})

    def ask(p: Persona) -> tuple[str, PersonaView | None, str | None]:
        content = shared + [
            {
                "type": "text",
                "text": (
                    f"You are: {p.who}\nGive this person's reaction. still_watching must have exactly {n} "
                    f"entries (t=1s .. t={n}s)."
                ),
            }
        ]
        try:
            v = claude.parse(
                stage="panel",
                model=model,
                system=SYSTEM,
                content=content,
                schema=PersonaView,
                effort="low",
                max_tokens=8000,
            )
            return p.key, v, None
        except Exception as exc:  # noqa: BLE001 - one persona failing doesn't sink the verdict
            return p.key, None, f"{p.key}: {exc}"

    verdict = Verdict(concept_id=concept_id, duration=playback.duration)
    # First persona alone writes the cache; the rest read it.
    results = [ask(personas[0])]
    with ThreadPoolExecutor(max_workers=7) as pool:
        results += list(pool.map(ask, personas[1:]))
    for key, v, err in results:
        if v is not None:
            verdict.views[key] = v
        if err:
            verdict.errors.append(err)
    if verdict.views:
        (
            verdict.curve,
            verdict.hold3,
            verdict.completion,
            verdict.avg_watch_frac,
            verdict.engagement,
            verdict.fitness,
        ) = score(list(verdict.views.values()), playback.duration)
    return verdict
