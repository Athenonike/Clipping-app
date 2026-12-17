"""Claude calls for watching, contrasting and judging.

Direct (threaded) or through the Batches API (half price).
"""

from __future__ import annotations

import base64
import json
import logging
import random
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

import anthropic

from . import signals
from .store import Video

log = logging.getLogger("media.watch")

MODEL = "claude-opus-5-5"
PRICES_PER_MTOK = {
    "claude-opus-5-5": (4.0, 20.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-haiku-5-5": (0.10, 0.50),
}


@dataclass
class Spend:
    input_tokens: int = 0
    output_tokens: int = 0
    usd: float = 0.0
    calls: int = 0
    lock: threading.Lock = field(default_factory=threading.Lock)

    def add(self, model: str, usage: Any, batch: bool) -> None:
        pi, po = PRICES_PER_MTOK.get(model, (4.0, 20.0))
        k = 0.5 if batch else 1.0
        with self.lock:
            self.input_tokens += usage.input_tokens
            self.output_tokens += usage.output_tokens
            self.usd += k * (usage.input_tokens * pi + usage.output_tokens * po) / 1e6
            self.calls += 1


# ---------- prompt pieces ----------


def frame_blocks(v: Video, label: str = "") -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for t, path in v.frames:
        out.append({"type": "text", "text": f"{label}frame at {t:.2f}s"})
        out.append(
            {
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": "image/jpeg",
                    "data": base64.standard_b64encode(path.read_bytes()).decode(),
                },
            }
        )
    return out


def describe(v: Video) -> str:
    sig = signals.compute(v.capture)
    return (
        f"Title: {v.title}\nDuration: {v.duration:.1f}s\n"
        f"Measured: {json.dumps(sig)}\n"
        f"Cut times (s): {signals.cut_times(v.capture)[:80]}\n"
        f"Auto-captions (speech, with start times): {signals.transcript_text(v.capture) or '(none)'}"
    )


SCORE_KEYS = [
    "hook_strength",
    "visual_interest_first_3s",
    "clarity_of_premise",
    "curiosity",
    "payoff_satisfaction",
    "emotional_intensity",
    "rewatchability",
    "shareability",
    "novelty",
]

_STR = {"type": "string"}
_BOOL = {"type": "boolean"}
_NUM = {"type": "number"}


def _obj(props: dict[str, Any]) -> dict[str, Any]:
    return {"type": "object", "additionalProperties": False, "required": list(props), "properties": props}


# Edit recipe: the editing decisions a video makes, in a form an "editor" model could later learn to output.
EDIT_RECIPE_SCHEMA = _obj(
    {
        "shots": {
            "type": "array",
            "description": "Shots in order (use the cut times; merge tiny ones; at most 20).",
            "items": _obj(
                {
                    "start_s": _NUM,
                    "end_s": _NUM,
                    "content": _STR,
                    "framing": {
                        "type": "string",
                        "enum": [
                            "extreme_close",
                            "close",
                            "medium",
                            "wide",
                            "screen",
                            "graphic",
                            "split_screen",
                            "pip_overlay",
                        ],
                    },
                    "camera": {
                        "type": "string",
                        "enum": ["static", "handheld", "pan_zoom", "tracking", "n/a"],
                    },
                    "on_screen_text": _STR,
                    "text_position": {
                        "type": "string",
                        "enum": ["none", "top", "upper_third", "middle", "lower_third", "bottom"],
                    },
                    "beat": {
                        "type": "string",
                        "enum": ["hook", "setup", "build", "turn", "payoff", "cta", "filler"],
                    },
                }
            ),
        },
        "text_style": _obj(
            {
                "kind": {
                    "type": "string",
                    "enum": [
                        "none",
                        "title_card",
                        "word_by_word_captions",
                        "sentence_captions",
                        "labels_annotations",
                        "mixed",
                    ],
                },
                "font_weight": {"type": "string", "enum": ["n/a", "regular", "bold", "heavy"]},
                "case": {"type": "string", "enum": ["n/a", "sentence", "upper", "mixed"]},
                "colors": _STR,
                "background": {
                    "type": "string",
                    "enum": ["n/a", "none", "outline_or_shadow", "box", "highlight_word"],
                },
                "words_on_screen_at_once": {"type": "integer"},
            }
        ),
        "sound": _obj(
            {
                "voice": {
                    "type": "string",
                    "enum": ["none", "on_camera", "voiceover", "ai_voice", "dialogue"],
                },
                "music": {
                    "type": "string",
                    "enum": ["none", "background_bed", "trending_song", "dramatic_score", "unknown"],
                },
                "sfx": _BOOL,
                "sound_drives_edit": {
                    "type": "boolean",
                    "description": "Cuts land on beats or sound effects.",
                },
            }
        ),
        "seconds_to_premise": {
            "type": "number",
            "description": "When a new viewer knows what the video is about.",
        },
        "loop_ending": {"type": "boolean", "description": "Ending flows back into the start."},
    }
)

NOTES_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "edit_recipe",
        "hook_description",
        "first_frame_face",
        "first_frame_text",
        "hook_type",
        "format",
        "text_overlay",
        "captions_burned_in",
        "pacing",
        "payoff_timing",
        "tone",
        "production",
        "swipe_risk",
        "what_is_new",
        "summary",
        "scores",
    ],
    "properties": {
        "edit_recipe": EDIT_RECIPE_SCHEMA,
        "hook_description": {
            "type": "string",
            "description": "What a viewer sees and hears in the first 3 seconds.",
        },
        "first_frame_face": {"type": "boolean"},
        "first_frame_text": {
            "type": "string",
            "description": "On-screen text in the first frame, verbatim, or empty.",
        },
        "hook_type": {
            "type": "string",
            "enum": [
                "question",
                "bold_claim",
                "shock_visual",
                "curiosity_gap",
                "demonstration",
                "story_open",
                "list_or_number",
                "meme_or_trend",
                "result_first",
                "none",
            ],
        },
        "format": {
            "type": "string",
            "enum": [
                "talking_head",
                "screen_recording",
                "voiceover_broll",
                "text_slideshow",
                "action_demo",
                "skit",
                "news_or_clip_repost",
                "animation",
                "other",
            ],
        },
        "text_overlay": {"type": "string", "enum": ["none", "light", "heavy"]},
        "captions_burned_in": {"type": "boolean"},
        "pacing": {"type": "string", "enum": ["slow", "medium", "fast"]},
        "payoff_timing": {"type": "string", "enum": ["first_3s", "early", "middle", "end", "none"]},
        "tone": {"type": "string"},
        "production": {
            "type": "string",
            "enum": ["raw_phone", "clean_creator", "heavily_edited", "repurposed_clip"],
        },
        "swipe_risk": {
            "type": "string",
            "description": "Where a viewer is most likely to swipe away, and why.",
        },
        "what_is_new": {"type": "string", "description": "What is surprising or new here, if anything."},
        "summary": {"type": "string"},
        "scores": {
            "type": "object",
            "additionalProperties": False,
            "required": SCORE_KEYS,
            "properties": {k: {"type": "integer", "description": "1-10"} for k in SCORE_KEYS},
        },
    },
}

NOTES_SYSTEM = (
    "You are a short-form video analyst. You are watching a YouTube Short through still frames (every 0.5 s "
    "for the first 3 s, then spread evenly to the end), its auto-captions, and measurements taken while it "
    "played (cuts = hard visual changes between 0.25 s samples; audio_* = loudness/brightness; words_per_s "
    "from captions). You do not know how it performed. Describe what is actually on screen and heard, "
    "especially in the first 3 seconds, and score it honestly against the best Shorts in its niche. Scores: "
    "1-10, 5 = typical."
)

CONTRAST_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["differences", "mainly_topic_or_luck", "summary"],
    "properties": {
        "differences": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["factor", "hit", "flop", "controllable", "weight"],
                "properties": {
                    "factor": {"type": "string"},
                    "hit": {"type": "string"},
                    "flop": {"type": "string"},
                    "controllable": {"type": "boolean"},
                    "weight": {"type": "integer", "description": "1-3"},
                },
            },
        },
        "mainly_topic_or_luck": {"type": "boolean"},
        "summary": {"type": "string"},
    },
}

CONTRAST_SYSTEM = (
    "Two Shorts from the same creator, posted within weeks of each other at similar length. One broke out "
    "(far above the creator's usual views), the other flopped (far below). You get your own notes from "
    "watching each, plus measurements. List the differences that most plausibly explain the gap, most "
    "important first (at most 6). Separate craft a creator controls (hook, first frame, pacing, format, "
    "text, payoff) from topic, timing and luck. Say if the gap looks mainly topic or luck rather than craft."
)

JUDGE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["reasons", "winner", "confidence"],
    "properties": {
        "reasons": {"type": "string"},
        "winner": {"type": "string", "enum": ["A", "B"]},
        "confidence": {"type": "number", "description": "0.5-1.0"},
    },
}

JUDGE_TASK = (
    "These two Shorts are from the same creator, posted within weeks of each other at similar length. "
    "Exactly one of them broke out (got several times the creator's usual views) and the other flopped. "
    "Decide which one broke out. Think about what makes a viewer stop scrolling in the first seconds, keep "
    "watching, rewatch and share. Confidence is your probability (0.5-1.0) that your pick is right; a coin "
    "flip is 0.5."
)


def notes_params(v: Video) -> dict[str, Any]:
    content = [*frame_blocks(v), {"type": "text", "text": describe(v)}]
    return {
        "model": MODEL,
        "max_tokens": 6000,
        "system": NOTES_SYSTEM,
        "output_config": {"effort": "low", "format": {"type": "json_schema", "schema": NOTES_SCHEMA}},
        "messages": [{"role": "user", "content": content}],
    }


def contrast_params(hit: Video, flop: Video, notes: dict[str, Any]) -> dict[str, Any]:
    text = "\n\n".join(
        f"=== {lab} ===\n{describe(v)}\nYour notes from watching it: {json.dumps(notes[v.id])}"
        for lab, v in (("BROKE OUT", hit), ("FLOPPED", flop))
    )
    return {
        "model": MODEL,
        "max_tokens": 6000,
        "system": CONTRAST_SYSTEM,
        "output_config": {"effort": "low", "format": {"type": "json_schema", "schema": CONTRAST_SCHEMA}},
        "messages": [{"role": "user", "content": text}],
    }


def judge_params(a: Video, b: Video, mode: str, playbook: str | None = None) -> dict[str, Any]:
    """mode: 'title' (titles only), 'watch' (frames+captions+measurements), 'watch_playbook'."""
    system = "You are an expert at predicting which short-form videos break out."
    if mode == "watch_playbook" and playbook:
        system += (
            "\n\nA playbook learned from other creators' hit-vs-flop pairs (use it as evidence, not as "
            "rules; it is weak on its own):\n" + playbook
        )
    content: list[dict[str, Any]] = [{"type": "text", "text": JUDGE_TASK}]
    for lab, v in (("A", a), ("B", b)):
        if mode == "title":
            content.append(
                {
                    "type": "text",
                    "text": f"=== Video {lab} ===\nTitle: {v.title}\nDuration: {v.duration:.0f}s",
                }
            )
        else:
            content.append({"type": "text", "text": f"=== Video {lab} ==="})
            content.extend(frame_blocks(v, f"Video {lab} "))
            content.append({"type": "text", "text": describe(v)})
    return {
        "model": MODEL,
        "max_tokens": 8000,
        "system": system,
        "output_config": {"effort": "medium", "format": {"type": "json_schema", "schema": JUDGE_SCHEMA}},
        "messages": [{"role": "user", "content": content}],
    }


# ---------- running ----------


def _parse(msg: Any) -> dict[str, Any] | None:
    if getattr(msg, "stop_reason", None) == "refusal":
        return None
    text = "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")
    try:
        parsed: dict[str, Any] = json.loads(text)
        return parsed
    except json.JSONDecodeError:
        return None


def run_direct(
    jobs: dict[str, dict[str, Any]],
    spend: Spend,
    workers: int = 8,
    on_result: Callable[[str, dict[str, Any] | None], None] | None = None,
) -> dict[str, Any]:
    client = anthropic.Anthropic(max_retries=4)
    results: dict[str, Any] = {}

    def one(key: str) -> None:
        p = jobs[key]
        try:
            msg = client.messages.create(**p)
            spend.add(p["model"], msg.usage, batch=False)
            results[key] = _parse(msg)
        except anthropic.APIError as e:  # keep going; the key is reported as missing
            log.warning("call %s failed: %s", key, e)
            results[key] = None
        if on_result:
            on_result(key, results[key])

    with ThreadPoolExecutor(workers) as ex:
        list(ex.map(one, list(jobs)))
    return results


def run_batch(
    jobs: dict[str, dict[str, Any]],
    spend: Spend,
    poll_s: int = 30,
    on_result: Callable[[str, dict[str, Any] | None], None] | None = None,
) -> dict[str, Any]:
    client = anthropic.Anthropic(max_retries=4)
    results: dict[str, Any] = {}
    keys = list(jobs)
    # The Batches API caps a request body (256 MB); frames make each request ~100-250 KB, so chunk.
    for start in range(0, len(keys), 400):
        chunk = keys[start : start + 400]
        reqs: list[Any] = [{"custom_id": k, "params": jobs[k]} for k in chunk]
        batch = client.messages.batches.create(requests=reqs)
        log.info("batch %s submitted (%d requests)", batch.id, len(chunk))
        while True:
            b = client.messages.batches.retrieve(batch.id)
            if b.processing_status == "ended":
                break
            time.sleep(poll_s + random.random())  # noqa: S311 - jitter
        for r in client.messages.batches.results(batch.id):
            if r.result.type == "succeeded":
                spend.add(jobs[r.custom_id]["model"], r.result.message.usage, batch=True)
                results[r.custom_id] = _parse(r.result.message)
            else:
                results[r.custom_id] = None
            if on_result:
                on_result(r.custom_id, results[r.custom_id])
    return results
