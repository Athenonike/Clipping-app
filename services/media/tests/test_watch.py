import base64
import json
from pathlib import Path

from media.watch import evaluate, learn, signals, store

JPEG = base64.b64encode(b"\xff\xd8\xff\xd9").decode()


def _capture(vid: str, cuts: list[float], dur: float = 20.0) -> dict:
    vis, t = [], 0.0
    while t < dur:
        vis.append([t, 40.0 if any(abs(t - c) < 1e-6 for c in cuts) else 2.0])
        t += 0.25 if t < 3 else 0.5
    audio = [[i * 0.05, 0.1, 800, 0.001, 20] for i in range(200)]
    return {
        "id": vid,
        "ok": True,
        "duration": dur,
        "meta": {"title": f"title {vid}"},
        "frames": [{"t": 0.0, "jpeg": "data:image/jpeg;base64," + JPEG}] * 10,
        "visual": vis,
        "audio": audio,
        "transcript": {
            "events": [{"t": 0.4, "d": 1, "text": "[Music]"}, {"t": 1.0, "d": 2, "text": "three easy wins"}]
        },
    }


def test_signals_counts_cuts_and_speech() -> None:
    s = signals.compute(_capture("a", [0.5, 2.0, 5.0, 9.0]))
    assert s["cuts"] == 4 and s["cuts_first_3s"] == 2 and s["first_cut_s"] == 0.5
    assert s["longest_shot_s"] == 11.0
    assert s["music_tag"] is True and s["spoken_words"] == 3 and s["first_word_s"] == 1.0
    assert s["audio_silence_frac"] == 0.0


def test_import_and_load_roundtrip(tmp_path: Path) -> None:
    f = tmp_path / "batch.json"
    f.write_text(json.dumps({"videos": [_capture("a", [1.0]), {"id": "b", "ok": False}]}))
    assert store.import_batches([f], tmp_path) == (1, 1)
    v = store.load(tmp_path, "a")
    assert v and len(v.frames) == 10 and v.frames[0][1].read_bytes().startswith(b"\xff\xd8")
    assert "jpeg" not in (tmp_path / "videos" / "a" / "capture.json").read_text()


def test_sign_test_and_paired_stats() -> None:
    assert evaluate.summarize([]) == {"pairs": 0}
    assert learn.sign_test_p(10, 0) < 0.01 and learn.sign_test_p(5, 5) == 1.0
    pairs = [({"x": 2.0}, {"x": 1.0})] * 9 + [({"x": 0.0}, {"x": 1.0})]
    row = learn.paired_stats(pairs)[0]
    assert row["hit_higher"] == 9 and row["flop_higher"] == 1 and row["p"] < 0.05


def test_order_averaging_cancels_position_bias() -> None:
    # A judge that always says "A" with 0.8 is worth exactly a coin flip after averaging both orders.
    ph = evaluate.p_hit_from_orders({"winner": "A", "confidence": 0.8}, {"winner": "A", "confidence": 0.8})
    assert ph is not None and abs(ph - 0.5) < 1e-9
    s = evaluate.summarize([0.9] * 30 + [0.2] * 10)
    assert s["accuracy"] == 0.75 and s["ci95"][0] > 0.5 and s["p_vs_coin"] < 0.01
