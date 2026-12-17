"""Stage A LLM judge: listwise rubric scores for many candidates at once.

Candidates are shuffled (seeded) and split into chunks that are judged side by side in parallel calls, so
one call sees ~25 candidates and compares them, and 300 candidates finish in one call's time. The rubric
and the retrieved context sit in a cached system prompt shared by every chunk of a batch.

The design doc is explicit that zero-shot judges are near chance at picking winners; this stage filters
weak candidates and enforces known best practice. Treat its scores as a prior, not a prediction.
"""

from __future__ import annotations

import json
import logging
import random
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Protocol

from pydantic import BaseModel

from .config import ScoringSettings
from .retrieval import PatternRef, RetrievalContext
from .rubric import MAX_ONSCREEN_WORDS, RUBRIC_VERSION, rule_fallback_scores

log = logging.getLogger("media.scoring")

# USD per million tokens (input, output). Cache reads bill at 0.1x input, cache writes at 1.25x. Check
# https://platform.claude.com/docs/en/about-claude/pricing before relying on the cost report.
PRICES_PER_MTOK: dict[str, tuple[float, float]] = {
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-opus-5-5": (4.00, 20.00),
}
JUDGED = ("specific", "pain_or_result", "fast_payoff", "creator_fit")


@dataclass
class JudgeItem:
    key: int  # position in the caller's candidate list
    hook_text: str
    hook_type: str
    format: str
    length_s: float
    on_screen_text: str | None = None
    caption_text: str | None = None
    cta_type: str | None = None
    patterns: list[str] = field(default_factory=list)


@dataclass
class Judgment:
    scores: dict[str, float]
    veto: str | None = None
    reason: str | None = None
    source: str = "rules"


@dataclass
class JudgeRun:
    judgments: dict[int, Judgment]
    source: str
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cost_usd: float = 0.0
    calls: int = 0
    failed_calls: int = 0


class Judge(Protocol):
    name: str

    def judge(self, items: list[JudgeItem], ctx: RetrievalContext, seed: int) -> JudgeRun: ...


class RulesJudge:
    """Offline judge: keyword proxies. Good enough to exercise the pipeline, not to rank hooks."""

    name = "rules"

    def judge(self, items: list[JudgeItem], ctx: RetrievalContext, seed: int) -> JudgeRun:
        out = {
            it.key: Judgment(
                rule_fallback_scores(it.hook_text, it.on_screen_text, it.caption_text), source="rules"
            )
            for it in items
        }
        return JudgeRun(out, source=self.name)


# --- Claude -------------------------------------------------------------------------------------------------
class _Item(BaseModel):
    id: int
    specific: int
    pain_or_result: int
    fast_payoff: int
    creator_fit: int
    veto: bool
    reason: str


class _Out(BaseModel):
    items: list[_Item]


_RUBRIC = f"""You judge candidate hooks for short vertical videos (TikTok, Instagram Reels, YouTube Shorts) \
that creators will film from their own accounts to promote a consumer app. A candidate is a hook line \
(spoken in the first 3 seconds), optional on-screen text, a creator-led format, a length and a caption.

Score every candidate 0-10 on each criterion, comparing candidates against each other (use the full range; \
do not give everything 6-8):
- specific: concrete (a number, a named situation, a named thing), not a generic claim \
like "this app is amazing".
- pain_or_result: names a pain the viewer feels or a concrete result they want.
- fast_payoff: delivers or clearly sets up the payoff within 3 seconds; no slow intro, no "hey guys".
- creator_fit: a creator can say or show it naturally in their own voice with their face, voice or reaction; \
not an ad read, not a script only a brand would say.

On-screen text should be at most {MAX_ONSCREEN_WORDS} words (scored separately; do not judge it).
Set veto=true only for a candidate that must never be posted: misleading or unverifiable claims (health, \
money, guaranteed results), clickbait whose payoff the video cannot deliver, anything that violates \
platform rules, or text that is broken or nonsensical. Otherwise veto=false.
reason: at most 12 words, the main strength or weakness.
Return one item per candidate, with its id."""


def _context_block(ctx: RetrievalContext) -> str:
    def lines(xs: list[str]) -> str:
        return "\n".join(f"- {x}" for x in xs) if xs else "- (none yet)"

    def pat(p: PatternRef) -> str:
        if p.strength is None:
            return f"{p.name} [{p.cluster_key}]"
        how = "more" if p.kind == "boost" else "less"
        ratio = p.strength if p.kind == "boost" else (1 / p.strength if p.strength > 0 else float("inf"))
        desc = f". {p.description}" if p.description else ""
        return f"{p.name} [{p.cluster_key}]: {ratio:.1f}x {how} common in viral posts than normal ones{desc}"

    pats = [pat(p) for p in ctx.patterns if p.kind == "boost"]
    avoid = [pat(p) for p in ctx.patterns if p.kind == "avoid"]
    viral = [f"({e.hook_type or '?'}) {e.text}" for e in ctx.viral_examples]
    hits = [f"({e.hook_type or '?'}, {e.format or '?'}) {e.text}" for e in ctx.own_hits]
    misses = [f"({e.hook_type or '?'}, {e.format or '?'}) {e.text}" for e in ctx.own_misses]
    niche = ", ".join(ctx.niches) or "unspecified"
    return (
        f"Niche: {niche}\n\n"
        "Patterns that over-index in viral posts (pattern_fit is scored separately from these):\n"
        f"{lines(pats)}\n\nPatterns that viral posts in this niche avoid:\n{lines(avoid)}\n\n"
        f"Hooks from viral posts in this niche:\n{lines(viral)}\n\n"
        f"Our own past hooks that at least doubled the creator's normal views:\n{lines(hits)}\n\n"
        f"Our own past hooks that underperformed (learn what to avoid):\n{lines(misses)}"
    )


def _item_json(i: int, it: JudgeItem) -> dict[str, Any]:
    d: dict[str, Any] = {"id": i, "hook": it.hook_text, "hook_type": it.hook_type, "format": it.format}
    if it.on_screen_text:
        d["on_screen"] = it.on_screen_text
    d["length_s"] = round(it.length_s)
    if it.caption_text:
        d["caption"] = it.caption_text[:300]
    if it.cta_type:
        d["cta"] = it.cta_type
    return d


class AnthropicJudge:
    def __init__(self, s: ScoringSettings, client: Any = None) -> None:
        self.s = s
        self.model = s.scorer_judge_model
        self.name = f"llm:{self.model}"
        if client is None:
            import anthropic

            key = s.anthropic_api_key.get_secret_value() if s.anthropic_api_key else None
            client = anthropic.Anthropic(api_key=key, max_retries=2, timeout=90.0)
        self._client = client

    def _call(self, system: list[dict[str, Any]], chunk: list[JudgeItem]) -> tuple[list[_Item], Any]:
        payload = json.dumps([_item_json(i, it) for i, it in enumerate(chunk)], ensure_ascii=False)
        kwargs: dict[str, Any] = {
            "model": self.model,
            "max_tokens": 16000,
            "system": system,
            "output_config": {"effort": self.s.scorer_judge_effort},
            "messages": [{"role": "user", "content": f"Candidates:\n{payload}"}],
            "output_format": _Out,
        }
        # Server-side refusal fallback where the model supports it (not Haiku).
        if "haiku" not in self.model:
            kwargs |= {"betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default"}
        resp = self._client.beta.messages.parse(**kwargs)
        parsed: _Out | None = resp.parsed_output
        if resp.stop_reason == "refusal" or parsed is None:
            raise RuntimeError(f"judge returned no scores (stop_reason={resp.stop_reason})")
        return parsed.items, resp.usage

    def judge(self, items: list[JudgeItem], ctx: RetrievalContext, seed: int) -> JudgeRun:
        order = list(items)
        random.Random(seed).shuffle(order)  # noqa: S311 - position-bias control, not security
        size = self.s.scorer_chunk_size
        chunks = [order[i : i + size] for i in range(0, len(order), size)]
        system: list[dict[str, Any]] = [
            {"type": "text", "text": _RUBRIC},
            {"type": "text", "text": _context_block(ctx), "cache_control": {"type": "ephemeral"}},
        ]
        run = JudgeRun({}, source=self.name)
        pin, pout = PRICES_PER_MTOK.get(self.model, (0.0, 0.0))
        rules = RulesJudge()

        def work(chunk: list[JudgeItem]) -> tuple[list[JudgeItem], list[_Item] | None, Any, Exception | None]:
            try:
                got, usage = self._call(system, chunk)
                return chunk, got, usage, None
            except Exception as exc:  # noqa: BLE001 - one bad chunk falls back to rules, never fails the batch
                return chunk, None, None, exc

        with ThreadPoolExecutor(max_workers=min(self.s.scorer_max_parallel, max(1, len(chunks)))) as pool:
            results = list(pool.map(work, chunks))
        for chunk, got, usage, exc in results:
            run.calls += 1
            if usage is not None:
                i = int(getattr(usage, "input_tokens", 0) or 0)
                o = int(getattr(usage, "output_tokens", 0) or 0)
                cr = int(getattr(usage, "cache_read_input_tokens", 0) or 0)
                cw = int(getattr(usage, "cache_creation_input_tokens", 0) or 0)
                run.input_tokens += i
                run.output_tokens += o
                run.cache_read_tokens += cr
                run.cache_write_tokens += cw
                run.cost_usd += (i * pin + cr * pin * 0.1 + cw * pin * 1.25 + o * pout) / 1_000_000
            by_id = {x.id: x for x in got or []}
            if exc is not None:
                run.failed_calls += 1
                log.warning("judge chunk of %d failed, using rules: %s", len(chunk), exc)
            for i, it in enumerate(chunk):
                x = by_id.get(i)
                if x is None:
                    fb = rules.judge([it], ctx, seed).judgments[it.key]
                    fb.source = f"rules (fallback from {self.name})"
                    run.judgments[it.key] = fb
                    continue
                scores = {k: float(min(10, max(0, getattr(x, k)))) for k in JUDGED}
                run.judgments[it.key] = Judgment(
                    scores, veto=("judge: " + x.reason) if x.veto else None, reason=x.reason, source=self.name
                )
        return run


def get_judge(s: ScoringSettings) -> Judge:
    kind = s.scorer_judge
    if kind == "auto":
        kind = "anthropic" if s.anthropic_api_key else "rules"
    return AnthropicJudge(s) if kind == "anthropic" else RulesJudge()


def judge_version(j: Judge) -> str:
    return f"{RUBRIC_VERSION}+{j.name}"
