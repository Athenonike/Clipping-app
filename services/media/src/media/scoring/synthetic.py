"""Synthetic candidates and a fake Claude client, for the benchmark and tests. Not training data."""

from __future__ import annotations

import json
import random
import re
import time
import uuid
from dataclasses import dataclass
from typing import Any

from clipping_contracts.models import VariantSpec

from .retrieval import Example, PatternRef, RetrievalContext

HOOKS: dict[str, list[str]] = {
    "curiosity": [
        "Nobody tells you this about {thing}",
        "The {thing} trick I wish I knew sooner",
        "Wait until you see what {app} does with {thing}",
        "Why is no one talking about this {thing} hack",
    ],
    "problem": [
        "Tired of {pain}? Watch this",
        "Stop {pain} every single week",
        "If {pain} drives you crazy, try this",
        "I was {pain} until I found {app}",
    ],
    "pov": [
        "POV: you finally fixed {pain}",
        "POV: your {thing} sorts itself out",
        "POV: you found the app that ends {pain}",
    ],
    "demo_first": [
        "Watch {app} plan my whole {thing} in 10 seconds",
        "This is {app} doing my {thing} for me",
        "One tap and my {thing} is done",
    ],
    "challenge": [
        "I tried {app} for 30 days, here's what happened",
        "Can {app} really fix {pain} in a week?",
        "I let an app run my {thing} for a week",
    ],
    "comparison": [
        "My {thing} before vs after {app}",
        "{app} vs a spreadsheet for {thing}",
        "Cheap vs expensive ways to handle {thing}",
    ],
    "reaction": [
        "Replying to the comment that said {app} can't do this",
        "My reaction when {app} saved me 3 hours",
        "Reacting to the worst {thing} advice online",
    ],
    "list": [
        "3 apps that fixed my {thing}",
        "5 {thing} mistakes you're making",
        "3 reasons {pain} keeps happening",
    ],
}
THINGS = ["budget", "meal plan", "workout plan", "study schedule", "inbox", "grocery list", "sleep routine"]
PAINS = ["overspending", "skipping workouts", "missing deadlines", "wasting food", "doomscrolling at 2am"]
FORMATS = ["talking_head_screen", "green_screen", "reaction_split", "voiceover_broll", "skit", "clip_edit"]


def candidates(n: int = 300, seed: int = 7, moments: int = 8) -> list[VariantSpec]:
    rng = random.Random(seed)  # noqa: S311 - synthetic data
    campaign = uuid.UUID(int=rng.getrandbits(128))
    moment_ids = [uuid.UUID(int=rng.getrandbits(128)) for _ in range(moments)]
    out = []
    types = list(HOOKS)
    for i in range(n):
        ht = types[i % len(types)]
        tmpl = rng.choice(HOOKS[ht])
        hook = tmpl.format(thing=rng.choice(THINGS), pain=rng.choice(PAINS), app="Planly")
        on_screen = hook if rng.random() < 0.3 else " ".join(hook.split()[: rng.randint(3, 12)])
        out.append(
            VariantSpec.model_validate(
                {
                    "variant_id": uuid.UUID(int=rng.getrandbits(128)),
                    "campaign_id": campaign,
                    "moment_id": rng.choice(moment_ids),
                    "hook_text": hook,
                    "hook_type": ht,
                    "format": rng.choice(FORMATS),
                    "on_screen_text": on_screen,
                    "caption_text": f"{hook} #productivity #{rng.choice(THINGS).replace(' ', '')}",
                    "length_s": rng.choice([12, 18, 25, 35, 45]),
                    "cta_type": rng.choice(["link", "download", "comment", None]),
                }
            )
        )
    return out


def context() -> RetrievalContext:
    return RetrievalContext(
        niches=["productivity"],
        patterns=[
            PatternRef("p1", "POV + named pain", "hook_named_pain|hook_type=pov", 2.4, ratio_ci_low=1.8),
            PatternRef("p2", "Result in a number", "hook_named_result|hook_number", 1.9),
            PatternRef("p3", "Demo before the how", "hook_type=demo_first", 1.6),
            PatternRef("p4", "Long hook", "hook_words=long", 0.5, kind="avoid", ratio_ci_high=0.7),
        ],
        viral_examples=[
            Example("POV: you stopped overspending without trying", "pov", "viral", 1.2),
            Example("This app planned my week in 8 seconds", "demo_first", "viral", 0.9),
        ],
    )


# --- fake Anthropic client: same surface AnthropicJudge uses, deterministic scores -------------------------
@dataclass
class _Usage:
    input_tokens: int
    output_tokens: int
    cache_read_input_tokens: int
    cache_creation_input_tokens: int


@dataclass
class _Resp:
    parsed_output: Any
    stop_reason: str
    usage: _Usage


class FakeClaude:
    """Mimics client.beta.messages.parse. Token counts are estimated at ~4 characters per token, with the
    system prompt written to cache once and read after, and ~45 output tokens per candidate. Latency is
    simulated."""

    def __init__(self, latency_s: float = 0.0, fail_every: int = 0, out_tokens_per_item: int = 45) -> None:
        self.latency_s, self.fail_every, self.per_item = latency_s, fail_every, out_tokens_per_item
        self.calls = 0
        self.kwargs: list[dict[str, Any]] = []
        self.beta = self
        self.messages = self

    def parse(self, **kw: Any) -> _Resp:
        self.calls += 1
        self.kwargs.append(kw)
        if self.latency_s:
            time.sleep(self.latency_s)
        if self.fail_every and self.calls % self.fail_every == 0:
            raise RuntimeError("simulated API error")
        content = kw["messages"][0]["content"]
        items = json.loads(content.split("\n", 1)[1])
        model = kw["output_format"]
        scored = []
        for it in items:
            h = it["hook"].lower()
            specific = 8 if re.search(r"\d", h) else 5
            pain = 8 if re.search(r"tired|stop|overspend|missing|wasting|skipping|mistake", h) else 4
            fast = 8 if len(h.split()) <= 9 else 5
            scored.append(
                {
                    "id": it["id"],
                    "specific": specific,
                    "pain_or_result": pain,
                    "fast_payoff": fast,
                    "creator_fit": 6,
                    "veto": "can't do this" in h,
                    "reason": "synthetic score",
                }
            )
        sys_chars = sum(len(b["text"]) for b in kw["system"])
        first = self.calls == 1
        usage = _Usage(
            input_tokens=len(content) // 4,
            output_tokens=self.per_item * len(items),
            cache_read_input_tokens=0 if first else sys_chars // 4,
            cache_creation_input_tokens=sys_chars // 4 if first else 0,
        )
        return _Resp(model.model_validate({"items": scored}), "end_turn", usage)
