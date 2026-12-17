"""Write hooks, on-screen text, openings and captions for each moment.

One LLM call per moment (in parallel) returns hooks across all 8 hook types plus caption options, conditioned
on the moment's own words, the brand and audience, the retrieved viral patterns and examples (V2), and our own
past hits and misses (V3). The template writer is the offline fallback, used for tests, local dev, and any
moment whose call fails, so one bad call never fails the batch.
"""

from __future__ import annotations

import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field

from ..scoring.judge import PRICES_PER_MTOK
from ..scoring.retrieval import RetrievalContext
from ..scoring.rubric import MAX_ONSCREEN_WORDS
from .config import GenerationSettings
from .source import MomentInfo, SourceContext
from .taxonomy import CAPTION_STYLES, HOOK_TYPES, MOMENT_KINDS, OPENINGS

log = logging.getLogger("media.generation")

PROMPT_VERSION = "hooks-w1"

HookTypeLit = Literal[
    "curiosity", "problem", "pov", "demo_first", "challenge", "comparison", "reaction", "list"
]
OpeningLit = Literal[
    "face_cam", "result_first", "screen_first", "text_card", "reaction_cold_open", "in_scene", "motion_hook"
]
CaptionLit = Literal["question", "story", "punchline", "how_to"]


class HookDraft(BaseModel):
    hook_type: HookTypeLit
    text: str = Field(description="Spoken first line, said in the first 3 seconds")
    on_screen_text: str = Field(
        description=f"Text on screen in the first 3 s, at most {MAX_ONSCREEN_WORDS} words"
    )
    opening: OpeningLit
    first_shot: str = Field(description="What the viewer sees in the first 1-2 seconds, at most 20 words")


class CaptionDraft(BaseModel):
    style: CaptionLit
    text: str


class MomentDraft(BaseModel):
    hooks: list[HookDraft]
    captions: list[CaptionDraft]
    comment_keyword: str = Field(description="One word viewers comment to get the link")


@dataclass
class WriterRun:
    drafts: dict[str, MomentDraft]  # moment id -> draft
    source: str
    calls: int = 0
    failed_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    notes: list[str] = field(default_factory=list)


class HookWriter(Protocol):
    name: str

    def write(self, src: SourceContext, ctx: RetrievalContext) -> WriterRun: ...


# --- cleaning ------------------------------------------------------------------------------------------
def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip().strip('"').strip()


def clean_draft(d: MomentDraft, per_type: int) -> MomentDraft:
    """Drop empty and duplicate hooks, cap each type at `per_type`, trim on-screen text to the word limit."""
    seen: set[str] = set()
    count: dict[str, int] = {}
    hooks: list[HookDraft] = []
    for h in d.hooks:
        text = _clean(h.text)
        key = re.sub(r"[^a-z0-9 ]", "", text.lower())
        if not text or key in seen or count.get(h.hook_type, 0) >= per_type:
            continue
        seen.add(key)
        count[h.hook_type] = count.get(h.hook_type, 0) + 1
        ost = " ".join(_clean(h.on_screen_text).split()[:MAX_ONSCREEN_WORDS])
        hooks.append(
            h.model_copy(update={"text": text, "on_screen_text": ost, "first_shot": _clean(h.first_shot)})
        )
    caps = [c.model_copy(update={"text": _clean(c.text)}) for c in d.captions if _clean(c.text)]
    kw = re.sub(r"[^A-Za-z0-9]", "", d.comment_keyword or "")[:20] or "LINK"
    return MomentDraft(hooks=hooks, captions=caps, comment_keyword=kw.upper())


# --- offline template writer ----------------------------------------------------------------------------
_TEMPLATES: dict[str, list[tuple[str, str, str]]] = {
    # (spoken line, on-screen text, opening)
    "curiosity": [
        ("Nobody told me {brand} could do this with {topic}", "wait for it", "result_first"),
        ("I found the weirdest fix for {topic}", "the {topic} fix", "face_cam"),
    ],
    "problem": [
        ("If {topic} keeps wrecking your week, watch this", "{topic} is the worst", "in_scene"),
        ("I was losing hours to {topic} every week", "hours lost to {topic}", "face_cam"),
    ],
    "pov": [
        ("POV: {topic} finally takes care of itself", "POV: {topic} solved", "in_scene"),
        ("POV: you stop stressing about {topic}", "POV: no more {topic} stress", "result_first"),
    ],
    "demo_first": [
        ("Watch {brand} handle {topic} in seconds", "{topic} in seconds", "screen_first"),
        ("This is me doing {topic} with one tap", "one tap", "result_first"),
    ],
    "challenge": [
        ("I bet you can't do {topic} faster than this", "try to beat this", "face_cam"),
        ("I tried fixing {topic} with only my phone for a week", "7 day {topic} test", "motion_hook"),
    ],
    "comparison": [
        ("{topic} the old way versus with {brand}", "old way vs new", "text_card"),
        ("Me before {brand} versus me after, {topic} edition", "before vs after", "result_first"),
    ],
    "reaction": [
        ("I did not expect this when I tried {topic}", "my face when", "reaction_cold_open"),
        ("My honest reaction to {brand} fixing {topic}", "honest reaction", "reaction_cold_open"),
    ],
    "list": [
        ("3 ways I stopped stressing about {topic}", "3 {topic} fixes", "text_card"),
        ("The 2 things that fixed {topic} for me", "2 things that worked", "face_cam"),
    ],
}


def _topic(m: MomentInfo) -> str:
    t = re.sub(r"[^\w\s'-]", "", (m.topic or MOMENT_KINDS.get(m.kind, "this")).lower()).strip()
    return " ".join(t.split()[:4]) or "this"


class TemplateWriter:
    """Deterministic fill-in-the-blank hooks. Exercises the pipeline; never good enough for creators."""

    name = "template"

    def __init__(self, per_type: int = 2) -> None:
        self.per_type = per_type

    def draft(self, src: SourceContext, m: MomentInfo) -> MomentDraft:
        topic = _topic(m)
        hooks = []
        for ht in HOOK_TYPES:
            for text, ost, opening in _TEMPLATES[ht][: self.per_type]:
                hooks.append(
                    HookDraft(
                        hook_type=ht,  # type: ignore[arg-type]
                        text=text.format(brand=src.brand_name, topic=topic),
                        on_screen_text=ost.format(brand=src.brand_name, topic=topic),
                        opening=opening,  # type: ignore[arg-type]
                        first_shot=OPENINGS[opening],
                    )
                )
        caps = [
            CaptionDraft(style="question", text=f"Anyone else fighting {topic}? #ad"),
            CaptionDraft(style="story", text=f"Spent months on {topic} before I tried {src.brand_name}. #ad"),
            CaptionDraft(style="punchline", text=f"{topic}: handled. #ad"),
            CaptionDraft(style="how_to", text=f"How I handle {topic} now, step by step. #ad"),
        ]
        return MomentDraft(hooks=hooks, captions=caps, comment_keyword=topic.split()[0].upper())

    def write(self, src: SourceContext, ctx: RetrievalContext) -> WriterRun:
        return WriterRun({m.id: self.draft(src, m) for m in src.moments}, source=self.name)


# --- Claude ---------------------------------------------------------------------------------------------
_SYSTEM = f"""You write opening hooks for short vertical videos (TikTok, Instagram Reels, YouTube Shorts) \
that real creators film on their own accounts to promote a consumer app. Each video is built around one \
moment from the brand's source footage. The goal is that viewers keep watching past 3 seconds and then \
install the app, measured against the creator's own normal views.

For the moment you are given, write {{per_type}} hooks for EACH of these hook types: {", ".join(HOOK_TYPES)}.
- curiosity: opens a gap the video closes. problem: names a pain the viewer has. pov: "POV:" framing of the \
viewer's own situation. demo_first: the app doing the thing, first. challenge: a test, bet or dare. \
comparison: old way vs new, before vs after, this vs that. reaction: the creator's genuine reaction. list: \
a numbered set.
- Hooks of the same type must take different angles (different pain, result, detail or framing), not \
paraphrases of each other.

Each hook has:
- text: the spoken first line. At most 15 words. Conversational, in a creator's own voice. Concrete: a \
number, a named situation, a named thing. Names a pain or a result. Pays off or clearly sets up the payoff \
within 3 seconds. No "hey guys", no intro, no brand slogans. Do not start with the brand name.
- on_screen_text: text on screen in the first 3 seconds. At most {MAX_ONSCREEN_WORDS} words. It complements \
the spoken line, it does not repeat it.
- opening: what the viewer sees first, one of: {"; ".join(f"{k} ({v})" for k, v in OPENINGS.items())}. \
Vary openings across hooks.
- first_shot: the concrete first shot for this hook, at most 20 words, specific to this moment.

Every hook must be deliverable by what the moment actually shows and says. Never make claims the footage \
cannot back up: no guaranteed results, no health, money or income promises, no fake scarcity, no \
impersonating a news outlet, no clickbait the video does not pay off. Do not mention that it is an ad; the \
disclosure is added separately.

Also write 4 captions, one per style ({", ".join(CAPTION_STYLES)}), each under 150 characters, in the \
creator's voice, ending with #ad. And a one-word comment_keyword viewers comment to get the link.

Use the patterns and examples below as evidence of what spreads in this niche, and avoid what our own past \
misses did. Do not copy example hooks."""


def _context_block(src: SourceContext, ctx: RetrievalContext) -> str:
    def lines(xs: list[str]) -> str:
        return "\n".join(f"- {x}" for x in xs) if xs else "- (none yet)"

    pats = [
        f"{p.name}: {p.strength:.1f}x more common in viral posts than in the same accounts' normal posts"
        + (f". {p.description}" if p.description else "")
        if p.strength is not None
        else p.name
        for p in ctx.patterns
    ]
    aud = {k: v for k, v in src.audience.items() if k != "niches"}
    viral = [f"({e.hook_type or '?'}) {e.text}" for e in ctx.viral_examples]
    hits = [f"({e.hook_type}, {e.format}) {e.text}" for e in ctx.own_hits]
    misses = [f"({e.hook_type}, {e.format}) {e.text}" for e in ctx.own_misses]
    return (
        f"Brand: {src.brand_name}\nApp category: {src.app_category or 'unspecified'}\n"
        f"Niche: {', '.join(src.niches) or 'unspecified'}\n"
        f"Audience: {json.dumps(aud, ensure_ascii=False) if aud else 'unspecified'}\n\n"
        f"Patterns that over-index in viral posts:\n{lines(pats)}\n\n"
        f"Hooks from viral posts in this niche:\n{lines(viral)}\n\n"
        f"Our own past hooks that at least doubled the creator's normal views:\n{lines(hits)}\n\n"
        f"Our own past hooks that underperformed (avoid what they did):\n{lines(misses)}"
    )


def _moment_prompt(m: MomentInfo) -> str:
    return json.dumps(
        {
            "moment_kind": m.kind,
            "kind_means": MOMENT_KINDS.get(m.kind, ""),
            "topic": m.topic,
            "why_it_was_picked": m.reason,
            "duration_s": round(m.duration_s, 1),
            "words_spoken_in_clip": m.text[:2000] or "(no speech)",
        },
        ensure_ascii=False,
    )


class AnthropicWriter:
    def __init__(self, s: GenerationSettings, client: Any = None) -> None:
        self.s = s
        self.model = s.gen_model
        self.name = f"llm:{self.model}"
        if client is None:
            import anthropic

            key = s.anthropic_api_key.get_secret_value() if s.anthropic_api_key else None
            client = anthropic.Anthropic(api_key=key, max_retries=2, timeout=180.0)
        self._client = client

    def _call(self, system: list[dict[str, Any]], m: MomentInfo) -> tuple[MomentDraft, Any]:
        kwargs: dict[str, Any] = {
            "model": self.model,
            "max_tokens": 16000,
            "system": system,
            "output_config": {"effort": self.s.gen_effort},
            "messages": [{"role": "user", "content": f"Moment:\n{_moment_prompt(m)}"}],
            "output_format": MomentDraft,
        }
        if "haiku" not in self.model:  # server-side refusal fallback where the model supports it
            kwargs |= {"betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default"}
        resp = self._client.beta.messages.parse(**kwargs)
        parsed: MomentDraft | None = resp.parsed_output
        if resp.stop_reason == "refusal" or parsed is None:
            raise RuntimeError(f"writer returned no hooks (stop_reason={resp.stop_reason})")
        return parsed, resp.usage

    def write(self, src: SourceContext, ctx: RetrievalContext) -> WriterRun:
        per_type = self.s.gen_hooks_per_type
        system: list[dict[str, Any]] = [
            {"type": "text", "text": _SYSTEM.replace("{per_type}", str(per_type))},
            {"type": "text", "text": _context_block(src, ctx), "cache_control": {"type": "ephemeral"}},
        ]
        run = WriterRun({}, source=self.name)
        pin, pout = PRICES_PER_MTOK.get(self.model, (0.0, 0.0))
        fallback = TemplateWriter(per_type)

        def work(m: MomentInfo) -> tuple[MomentInfo, MomentDraft | None, Any, Exception | None]:
            try:
                d, usage = self._call(system, m)
                return m, d, usage, None
            except Exception as exc:  # noqa: BLE001 - one bad moment falls back, never fails the batch
                return m, None, None, exc

        workers = min(self.s.gen_max_parallel, max(1, len(src.moments)))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(work, src.moments))
        for m, d, usage, exc in results:
            run.calls += 1
            if usage is not None:
                i = int(getattr(usage, "input_tokens", 0) or 0)
                o = int(getattr(usage, "output_tokens", 0) or 0)
                cr = int(getattr(usage, "cache_read_input_tokens", 0) or 0)
                cw = int(getattr(usage, "cache_creation_input_tokens", 0) or 0)
                run.input_tokens += i + cr + cw
                run.output_tokens += o
                run.cost_usd += (i * pin + cr * pin * 0.1 + cw * pin * 1.25 + o * pout) / 1_000_000
            cleaned = clean_draft(d, per_type) if d is not None else None
            if cleaned is None or len({h.hook_type for h in cleaned.hooks}) < 4:
                run.failed_calls += 1
                why = exc or "too few usable hooks"
                log.warning("hook writer failed for moment %s, using templates: %s", m.id, why)
                run.notes.append(f"moment {m.id}: template fallback ({type(exc).__name__ if exc else why})")
                cleaned = fallback.draft(src, m)
            run.drafts[m.id] = cleaned
        return run


def get_writer(s: GenerationSettings) -> HookWriter:
    kind = s.gen_writer
    if kind == "auto":
        kind = "anthropic" if s.anthropic_api_key else "template"
    return AnthropicWriter(s) if kind == "anthropic" else TemplateWriter(s.gen_hooks_per_type)
