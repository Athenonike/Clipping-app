"""Deterministic measurements from a capture: cuts, motion, loudness, speech timing."""

from __future__ import annotations

import re
from typing import Any

import numpy as np

CUT_DIFF = 25.0  # mean abs grey-level change (0-255) between samples (0.25 s to 3 s, then 0.5 s) = a cut


def compute(cap: dict[str, Any]) -> dict[str, float | int | bool | None]:
    dur = float(cap.get("duration") or 0.0)
    vis = np.array(cap.get("visual") or [[0.0, 0.0]], dtype=float)
    t, d = vis[:, 0], vis[:, 1]
    cuts = t[d >= CUT_DIFF]
    first3 = d[(t > 0) & (t <= 3.0)]
    later = d[t > 3.0]
    out: dict[str, float | int | bool | None] = {
        "duration_s": round(dur, 2),
        "cuts": int(len(cuts)),
        "cuts_per_10s": round(10 * len(cuts) / dur, 2) if dur else None,
        "cuts_first_3s": int(((cuts > 0) & (cuts <= 3.0)).sum()),
        "first_cut_s": float(cuts[0]) if len(cuts) else None,
        "longest_shot_s": _longest_shot(cuts, dur),
        "motion_first_3s": round(float(first3.mean()), 2) if len(first3) else None,
        "motion_rest": round(float(later.mean()), 2) if len(later) else None,
    }
    aud = np.array(cap.get("audio") or [], dtype=float)
    if aud.ndim == 2 and len(aud) > 10:
        at, rms, cen, flat = aud[:, 0], aud[:, 1], aud[:, 2], aud[:, 3]
        loud = rms > 0.01
        out.update(
            {
                "audio_rms_mean": round(float(rms.mean()), 4),
                "audio_rms_first_1s": round(float(rms[at <= 1.0].mean()), 4) if (at <= 1.0).any() else None,
                "audio_silence_frac": round(float(1 - loud.mean()), 3),
                "audio_dynamics": round(float(rms.std() / (rms.mean() + 1e-6)), 3),
                "audio_centroid_hz": round(float(np.median(cen[loud])), 0) if loud.any() else None,
                "audio_flatness": round(float(np.median(flat[loud])), 4) if loud.any() else None,
                "audio_starts_s": float(at[loud][0]) if loud.any() else None,
            }
        )
    tr = cap.get("transcript") or {}
    ev = tr.get("events") or []
    words = [e for e in ev if not re.fullmatch(r"\[.*\]", e["text"])]
    n_words = sum(len(e["text"].split()) for e in words)
    out.update(
        {
            "has_captions_track": bool(ev),
            "music_tag": any("[music]" in e["text"].lower() for e in ev),
            "spoken_words": n_words,
            "words_per_s": round(n_words / dur, 2) if dur else None,
            "first_word_s": round(words[0]["t"], 2) if words else None,
            "words_first_3s": sum(len(e["text"].split()) for e in words if e["t"] < 3.0),
        }
    )
    return out


def cut_times(cap: dict[str, Any]) -> list[float]:
    vis = np.array(cap.get("visual") or [[0.0, 0.0]], dtype=float)
    return [round(float(t), 2) for t, d in vis if d >= CUT_DIFF]


def _longest_shot(cuts: np.ndarray, dur: float) -> float | None:
    if not dur:
        return None
    edges = np.concatenate([[0.0], cuts, [dur]])
    return round(float(np.diff(edges).max()), 2)


def transcript_text(cap: dict[str, Any], limit: int = 1500) -> str:
    ev = (cap.get("transcript") or {}).get("events") or []
    s = " ".join(f"[{e['t']:.1f}s] {e['text']}" for e in ev)
    return s[:limit] + ("…" if len(s) > limit else "")
