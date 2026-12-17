"""Pattern write-ups: a short name and a one-paragraph description a strategist (and the generation
prompt) can use. Claude writes them when ANTHROPIC_API_KEY is set; otherwise, or if a call fails, a
template does. A pattern that was active last week keeps its name, so names are stable and only new
patterns cost a call."""

from __future__ import annotations

import logging
from typing import Any, Protocol

from pydantic import BaseModel, Field

from .config import CorpusSettings
from .patterns import MinedPattern, phrase, template_writeup

log = logging.getLogger("media.corpus")


class Writer(Protocol):
    name: str

    def write(self, m: MinedPattern, niche: str | None, examples: list[str]) -> tuple[str, str]: ...


class TemplateWriter:
    name = "template"

    def write(self, m: MinedPattern, niche: str | None, examples: list[str]) -> tuple[str, str]:
        return template_writeup(m)


class _Out(BaseModel):
    name: str = Field(description="4 to 8 words, plain, no quotes, e.g. 'POV that opens on a named pain'")
    description: str = Field(description="2 or 3 sentences: what the pattern is and how to use it in a hook")


_SYSTEM = (
    "You name patterns found in short-form videos (Shorts, Reels) for a team that writes hooks. A pattern "
    "is a combination of features that is over- or under-represented in a creator's breakout posts "
    "compared with the same creator's normal posts. Write for a strategist: plain words, no hype, no "
    "promises that it guarantees views. Describe only what the features and examples support. For an "
    "'avoid' pattern, say what to do instead."
)


class ClaudeWriter:
    def __init__(self, s: CorpusSettings, client: Any = None) -> None:
        import anthropic

        self.model = s.corpus_writeup_model
        self.name = f"llm:{self.model}"
        key = s.anthropic_api_key.get_secret_value() if s.anthropic_api_key else None
        self._client = client or anthropic.Anthropic(api_key=key, max_retries=3, timeout=60.0)

    def write(self, m: MinedPattern, niche: str | None, examples: list[str]) -> tuple[str, str]:
        _, fallback = template_writeup(m)
        prompt = "\n".join(
            [
                f"kind: {m.kind}",
                f"niche: {niche or 'all niches'}",
                "features: " + "; ".join(phrase(i) for i in m.items),
                f"evidence: {fallback}",
                "example hooks (titles or caption first lines of matching breakout posts):",
                *[f"- {e}" for e in examples[:5]],
            ]
        )
        resp = self._client.messages.parse(
            model=self.model,
            max_tokens=1024,
            system=_SYSTEM,
            messages=[{"role": "user", "content": prompt}],
            output_format=_Out,
        )
        out: _Out | None = resp.parsed_output
        if resp.stop_reason == "refusal" or out is None:
            raise RuntimeError(f"no write-up (stop_reason={resp.stop_reason})")
        # Keep the measured numbers verbatim; the model only adds the plain-words part.
        return out.name.strip()[:120], f"{out.description.strip()} {fallback}"


class FallbackWriter:
    def __init__(self, primary: Writer) -> None:
        self.primary, self.name = primary, primary.name

    def write(self, m: MinedPattern, niche: str | None, examples: list[str]) -> tuple[str, str]:
        try:
            return self.primary.write(m, niche, examples)
        except Exception as exc:  # noqa: BLE001
            log.warning("pattern write-up failed, using template: %s", exc)
            return template_writeup(m)


def get_writer(s: CorpusSettings) -> Writer:
    return FallbackWriter(ClaudeWriter(s)) if s.anthropic_api_key else TemplateWriter()
