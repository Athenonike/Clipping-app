"""Hook-type, structure and payoff labels.

Three labelers behind one interface: Claude (default when ANTHROPIC_API_KEY is set), Gemini Flash-Lite
(the design doc's original pick, used when only GEMINI_API_KEY is set) and offline keyword rules (tests,
local dev, and the fallback when an LLM call fails). The gold-set check (`media-features eval`) measures
agreement for any of them.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from typing import Any, Protocol

import httpx
from pydantic import BaseModel, ValidationError

from .config import FeatureSettings
from .schema import HOOK_TYPES, HookType, Payoff, Structure

log = logging.getLogger("media.features")

# USD per million tokens (input, output). Check before relying on the cost report:
# https://platform.claude.com/docs/en/about-claude/pricing and https://ai.google.dev/gemini-api/docs/pricing
PRICES_PER_MTOK: dict[str, tuple[float, float]] = {
    "claude-haiku-5-5": (0.10, 0.50),
    "gemini-2.5-flash-lite": (0.10, 0.40),
}


@dataclass
class LabelInput:
    first_line: str | None
    onscreen_text_3s: str | None
    transcript: str | None
    caption: str | None
    title: str | None
    duration_s: float | None
    cut_count: int | None


@dataclass
class Labels:
    hook_type: HookType | None
    structure: Structure | None
    payoff: Payoff | None
    source: str
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0


class Labeler(Protocol):
    name: str

    def label(self, x: LabelInput) -> Labels: ...


class _LLMLabels(BaseModel):
    hook_type: HookType
    structure: Structure
    payoff: Payoff


_SYSTEM = """You label short-form vertical videos (TikTok, Reels, Shorts) for a model that predicts \
which hooks perform. Use only the evidence given. Definitions:

hook_type, how the first 3 seconds grab attention:
- curiosity: teases something surprising or withheld ("you won't believe", "the one thing nobody tells you")
- problem: names a pain or frustration the viewer has ("tired of ...", "stop doing ...")
- pov: framed as "POV:" or a relatable first-person scenario
- demo_first: opens by showing the product or result in action before explaining
- challenge: a dare, test or experiment ("I tried X for 30 days", "can you ...")
- comparison: X vs Y, before vs after, cheap vs expensive
- reaction: reacting to another clip, comment, or event
- list: promises a numbered list ("3 apps that ...", "5 mistakes ...")

structure, how the whole video is organised: list, story, tutorial, before_after, reveal, or other.
payoff: "shown" if the promised result is shown on screen, "promised" if it is only promised, "none" if \
no payoff is set up."""

_MAX_TRANSCRIPT_CHARS = 2000


def _prompt(x: LabelInput) -> str:
    t = (x.transcript or "")[:_MAX_TRANSCRIPT_CHARS]
    parts = {
        "first spoken line (first 3 s)": x.first_line,
        "on-screen text in first 3 s": x.onscreen_text_3s,
        "transcript": t,
        "caption": x.caption,
        "title": x.title,
        "duration_s": x.duration_s,
        "cut_count": x.cut_count,
    }
    return "\n".join(f"{k}: {v}" for k, v in parts.items() if v not in (None, ""))


def _cost(model: str, i: int, o: int) -> float:
    pin, pout = PRICES_PER_MTOK.get(model, (0.0, 0.0))
    return (i * pin + o * pout) / 1_000_000


# --- offline rules ------------------------------------------------------------------------------------------
_RULES: list[tuple[HookType, re.Pattern[str]]] = [
    ("pov", re.compile(r"^\s*pov\b|\bpov:")),
    ("list", re.compile(r"^\W*(\d+|three|four|five|six|seven|ten|top \d+)\s+\w+")),
    ("comparison", re.compile(r"\b(vs\.?|versus|compared to|before and after|cheap\w* vs|better than)\b")),
    ("challenge", re.compile(r"\b(i tried|i tested|for \d+ days|challenge|can you|bet you can't)\b")),
    ("reaction", re.compile(r"\b(reacting to|my reaction|replying to|this comment|stitch)\b")),
    ("problem", re.compile(r"\b(tired of|struggl\w*|stop \w+ing|hate when|problem|mistake|annoy\w*)\b")),
    (
        "curiosity",
        re.compile(r"\b(nobody|no one|secret|you won't believe|wait for it|did you know|why|how)\b"),
    ),
]


class RulesLabeler:
    name = "rules"

    def label(self, x: LabelInput) -> Labels:
        text = " ".join(v for v in (x.onscreen_text_3s, x.first_line, x.caption, x.title) if v).lower()
        hook: HookType | None = next((h for h, rx in _RULES if rx.search(text)), None)
        if hook is None and text:
            hook = "demo_first" if not x.first_line else "curiosity"
        whole = " ".join(v for v in (x.transcript, x.caption) if v).lower()
        structure: Structure | None = None
        if whole:
            if re.search(r"\b(first|second|third|number (one|two|\d))\b", whole) or hook == "list":
                structure = "list"
            elif re.search(r"\b(step|how to|here's how|tutorial)\b", whole):
                structure = "tutorial"
            elif re.search(r"\b(before|after)\b", whole):
                structure = "before_after"
            elif re.search(r"\b(wait for it|reveal|the result)\b", whole):
                structure = "reveal"
            else:
                structure = "story" if re.search(r"\b(i was|so i|then|one day)\b", whole) else "other"
        return Labels(hook_type=hook, structure=structure, payoff=None, source="rules")


# --- Claude -------------------------------------------------------------------------------------------------
class AnthropicLabeler:
    def __init__(self, s: FeatureSettings, client: Any = None) -> None:
        import anthropic

        self.model = s.features_anthropic_model
        self.name = f"llm:{self.model}"
        key = s.anthropic_api_key.get_secret_value() if s.anthropic_api_key else None
        self._client = client or anthropic.Anthropic(api_key=key, max_retries=3, timeout=60.0)

    def label(self, x: LabelInput) -> Labels:
        resp = self._client.messages.parse(
            model=self.model,
            max_tokens=2048,
            output_config={"effort": "low"},
            system=_SYSTEM,
            messages=[{"role": "user", "content": _prompt(x)}],
            output_format=_LLMLabels,
        )
        i, o = int(resp.usage.input_tokens), int(resp.usage.output_tokens)
        parsed: _LLMLabels | None = resp.parsed_output
        if resp.stop_reason == "refusal" or parsed is None:
            raise LabelError(f"no labels (stop_reason={resp.stop_reason})")
        return Labels(
            parsed.hook_type, parsed.structure, parsed.payoff, self.name, i, o, _cost(self.model, i, o)
        )


# --- Gemini (REST; no SDK dependency) ---------------------------------------------------------------------
class GeminiLabeler:
    _URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

    def __init__(self, s: FeatureSettings, http: httpx.Client | None = None) -> None:
        self.model = s.features_gemini_model
        self.name = f"llm:{self.model}"
        if s.gemini_api_key is None:
            raise LabelError("GEMINI_API_KEY is not set")
        self._key = s.gemini_api_key.get_secret_value()
        self._http = http or httpx.Client(timeout=60.0)

    def label(self, x: LabelInput) -> Labels:
        schema = {
            "type": "OBJECT",
            "properties": {
                "hook_type": {"type": "STRING", "enum": list(HOOK_TYPES)},
                "structure": {
                    "type": "STRING",
                    "enum": ["list", "story", "tutorial", "before_after", "reveal", "other"],
                },
                "payoff": {"type": "STRING", "enum": ["promised", "shown", "none"]},
            },
            "required": ["hook_type", "structure", "payoff"],
        }
        body = {
            "systemInstruction": {"parts": [{"text": _SYSTEM}]},
            "contents": [{"role": "user", "parts": [{"text": _prompt(x)}]}],
            "generationConfig": {
                "responseMimeType": "application/json",
                "responseSchema": schema,
                "temperature": 0,
            },
        }
        r = self._http.post(
            self._URL.format(model=self.model), json=body, headers={"x-goog-api-key": self._key}
        )
        r.raise_for_status()
        data = r.json()
        try:
            text = data["candidates"][0]["content"]["parts"][0]["text"]
            parsed = _LLMLabels.model_validate(json.loads(text))
        except (KeyError, IndexError, json.JSONDecodeError, ValidationError) as exc:
            raise LabelError(f"unparseable Gemini response: {exc}") from exc
        usage = data.get("usageMetadata", {})
        i, o = int(usage.get("promptTokenCount", 0)), int(usage.get("candidatesTokenCount", 0))
        return Labels(
            parsed.hook_type, parsed.structure, parsed.payoff, self.name, i, o, _cost(self.model, i, o)
        )


class LabelError(Exception):
    pass


class FallbackLabeler:
    """Try the LLM; on any failure use the rules so one bad call never fails the whole job."""

    def __init__(self, primary: Labeler) -> None:
        self.primary, self.rules = primary, RulesLabeler()
        self.name = primary.name

    def label(self, x: LabelInput) -> Labels:
        try:
            return self.primary.label(x)
        except Exception as exc:  # noqa: BLE001
            log.warning("labeler %s failed, using rules: %s", self.primary.name, exc)
            out = self.rules.label(x)
            out.source = f"rules (fallback from {self.primary.name})"
            return out


def get_labeler(s: FeatureSettings) -> Labeler:
    kind = s.features_labeler
    if kind == "auto":
        kind = "anthropic" if s.anthropic_api_key else "gemini" if s.gemini_api_key else "rules"
    if kind == "anthropic":
        return FallbackLabeler(AnthropicLabeler(s))
    if kind == "gemini":
        return FallbackLabeler(GeminiLabeler(s))
    return RulesLabeler()
