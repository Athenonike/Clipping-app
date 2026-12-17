"""Fake Anthropic client for the hook writer: same surface AnthropicWriter uses (beta.messages.parse).

Returns template hooks with realistic token counts, plus deliberate noise (a duplicate hook, an over-long
on-screen line, an extra hook beyond the per-type cap) so the cleaning step is exercised. For tests and the
offline demo only; it says nothing about hook quality.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any

from .source import MomentInfo, SourceContext
from .writer import HookDraft, TemplateWriter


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


class FakeWriterClient:
    def __init__(
        self, src: SourceContext, latency_s: float = 0.0, fail_moments: set[str] | None = None
    ) -> None:
        self.src = src
        self.latency_s = latency_s
        self.fail_topics = fail_moments or set()
        self.calls = 0
        self.kwargs: list[dict[str, Any]] = []
        self.beta = self
        self.messages = self

    def parse(self, **kw: Any) -> _Resp:
        self.calls += 1
        self.kwargs.append(kw)
        if self.latency_s:
            time.sleep(self.latency_s)
        payload = json.loads(kw["messages"][0]["content"].split("\n", 1)[1])
        if payload["topic"] in self.fail_topics:
            raise RuntimeError("simulated API error")
        m = MomentInfo(
            id="x",
            start_s=0,
            end_s=payload["duration_s"],
            topic=payload["topic"],
            reason="",
            kind=payload["moment_kind"],
        )
        d = TemplateWriter(per_type=2).draft(self.src, m)
        noisy = list(d.hooks)
        noisy.append(noisy[0].model_copy())  # duplicate
        noisy.append(noisy[1].model_copy(update={"text": "An extra curiosity hook beyond the cap"}))
        noisy[2] = noisy[2].model_copy(
            update={"on_screen_text": "one two three four five six seven eight nine ten"}
        )
        out = kw["output_format"].model_validate(
            {
                "hooks": [h.model_dump() for h in noisy],
                "captions": [c.model_dump() for c in d.captions],
                "comment_keyword": "plan it!",
            }
        )
        sys_chars = sum(len(b["text"]) for b in kw["system"])
        first = self.calls == 1
        usage = _Usage(
            input_tokens=len(kw["messages"][0]["content"]) // 4,
            output_tokens=60 * len(noisy),
            cache_read_input_tokens=0 if first else sys_chars // 4,
            cache_creation_input_tokens=sys_chars // 4 if first else 0,
        )
        return _Resp(out, "end_turn", usage)


__all__ = ["FakeWriterClient", "HookDraft"]
