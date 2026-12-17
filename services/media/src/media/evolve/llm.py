"""Claude calls for the evolve loop: structured output, refusal fallback, cost ledger, budget cap."""

from __future__ import annotations

import base64
import threading
from dataclasses import dataclass, field
from typing import Any, TypeVar, cast

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)

# $ per million tokens (input, output). Cache reads bill at 10% of input, cache writes at 125%.
PRICES: dict[str, tuple[float, float]] = {
    "claude-opus-5-5": (4.0, 20.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-haiku-5-5": (0.10, 0.50),
}


class BudgetExceeded(RuntimeError):
    pass


@dataclass
class Ledger:
    budget_usd: float = 25.0
    cost_usd: float = 0.0
    calls: int = 0
    by_stage: dict[str, float] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def charge(self, stage: str, model: str, usage: Any) -> float:
        pin, pout = PRICES.get(model, (4.0, 20.0))
        i = int(getattr(usage, "input_tokens", 0) or 0)
        o = int(getattr(usage, "output_tokens", 0) or 0)
        cr = int(getattr(usage, "cache_read_input_tokens", 0) or 0)
        cw = int(getattr(usage, "cache_creation_input_tokens", 0) or 0)
        usd = (i * pin + cr * pin * 0.1 + cw * pin * 1.25 + o * pout) / 1_000_000
        with self._lock:
            self.cost_usd += usd
            self.calls += 1
            self.by_stage[stage] = self.by_stage.get(stage, 0.0) + usd
        return usd

    def check(self, reserve: float = 0.0) -> None:
        if self.cost_usd + reserve > self.budget_usd:
            raise BudgetExceeded(f"spent ${self.cost_usd:.2f} of ${self.budget_usd:.2f}")


def image_block(jpg_path: str) -> dict[str, Any]:
    with open(jpg_path, "rb") as fh:
        data = base64.standard_b64encode(fh.read()).decode()
    return {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": data}}


class Claude:
    """Thin wrapper; `client` is anything with the SDK's `beta.messages.parse` surface (tests pass a fake)."""

    def __init__(self, ledger: Ledger, client: Any = None, api_key: str | None = None) -> None:
        if client is None:
            import anthropic

            client = anthropic.Anthropic(api_key=api_key, max_retries=3, timeout=600.0)
        self.client = client
        self.ledger = ledger

    def parse(
        self,
        *,
        stage: str,
        model: str,
        system: str | list[dict[str, Any]],
        content: list[dict[str, Any]],
        schema: type[T],
        effort: str = "medium",
        max_tokens: int = 32000,
    ) -> T:
        self.ledger.check()
        kwargs: dict[str, Any] = {
            "model": model,
            "max_tokens": max_tokens,
            "system": system,
            "output_config": {"effort": effort},
            "messages": [{"role": "user", "content": content}],
            "output_format": schema,
        }
        if "haiku" not in model:
            kwargs |= {"betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default"}
        resp = self.client.beta.messages.parse(**kwargs)
        self.ledger.charge(stage, str(getattr(resp, "model", model) or model), resp.usage)
        parsed = resp.parsed_output
        if resp.stop_reason == "refusal" or parsed is None:
            raise RuntimeError(f"{stage}: no parseable output (stop_reason={resp.stop_reason})")
        return cast(T, parsed)
