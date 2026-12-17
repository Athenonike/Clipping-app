"""extract(): one function turns any video (or a metadata-only public example) into the signal row and
embeddings.

Order: probe -> audio + loudness -> transcript -> motion/cuts -> keyframes (faces, OCR, brightness, image
embeddings) -> text signals -> LLM labels -> text/audio embeddings -> cost. Each step that cannot run (no
file, no analyzer installed) leaves its fields None and says why in provenance.components.
"""

from __future__ import annotations

import resource
import time
import zoneinfo
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field

import numpy as np
import numpy.typing as npt

from . import text as textsig
from .analysis_adapter import Toolkit, fallback_loudness_per_second, grab_frames
from .config import FeatureSettings
from .inputs import KnownTranscript, SubjectInput
from .labels import Labeler, LabelInput
from .models import Analyzers, Frame
from .schema import EXTRACTOR_VERSION, EmbeddingRef, FeatureSignals, HookType, Structure

HOOK_WINDOW_S = 3.0
LOUD_DB = -40.0


@dataclass
class EmbeddingOut:
    kind: str  # embeddings.kind: transcript, caption, hook, keyframe, video, audio
    model: str
    vector: list[float]
    index: int | None = None


@dataclass
class FeatureRow:
    signals: FeatureSignals
    hook_type: HookType | None
    structure: Structure | None
    embeddings: list[EmbeddingOut] = field(default_factory=list)

    @property
    def cost_usd(self) -> float:
        return self.signals.provenance.cost_usd.get("total", 0.0)


def keyframe_times(duration_s: float, n: int) -> list[float]:
    """Frames at 0, 1, 2, 3 s (the hook window, for OCR) plus the rest spread evenly over the remainder."""
    if duration_s <= 0:
        return [0.0]
    last = max(duration_s - 0.1, 0.0)
    hook = [t for t in (0.0, 1.0, 2.0, 3.0) if t <= last]
    rest_n = max(n - len(hook), 0)
    start = min(HOOK_WINDOW_S + 0.5, last)
    rest = [start + (last - start) * (i + 1) / (rest_n + 1) for i in range(rest_n)] if last > start else []
    return [round(t, 3) for t in hook + rest][:n]


def _mean(xs: list[float]) -> float | None:
    return round(float(np.mean(xs)), 4) if xs else None


def _frame_similarity(a: Frame, b: Frame) -> float:
    """1 - mean abs difference of 32x32 grey thumbnails; 1.0 = identical."""

    def thumb(f: Frame) -> npt.NDArray[np.float32]:
        g = f.mean(axis=2).astype(np.float32)
        h, w = g.shape
        ys = (np.arange(32) * h // 32).clip(0, h - 1)
        xs = (np.arange(32) * w // 32).clip(0, w - 1)
        return g[np.ix_(ys, xs)] / 255.0

    return 1.0 - float(np.abs(thumb(a) - thumb(b)).mean())


class _Clock:
    def __init__(self) -> None:
        self.timings: dict[str, float] = {}

    @contextmanager
    def step(self, name: str) -> Iterator[None]:
        t0 = time.perf_counter()
        try:
            yield
        finally:
            self.timings[name] = round(self.timings.get(name, 0.0) + time.perf_counter() - t0, 3)


def extract(
    subject: SubjectInput,
    settings: FeatureSettings,
    toolkit: Toolkit,
    analyzers: Analyzers,
    labeler: Labeler,
    *,
    frame_grabber: Callable[[str, list[float]], list[Frame | None]] = grab_frames,
) -> FeatureRow:
    sig = FeatureSignals()
    prov = sig.provenance
    prov.components.update(analyzers.unavailable)
    clock = _Clock()
    cpu0 = _cpu_seconds()
    embeddings: list[EmbeddingOut] = []
    path = subject.video_path
    known = subject.analysis
    prov.subject_has_video = path is not None

    # --- probe ---------------------------------------------------------------------------------------------
    duration = known.duration_s if known else None
    width, height = (known.width, known.height) if known else (None, None)
    has_audio = known.has_audio if known else None
    if path and (duration is None or width is None or has_audio is None):
        with clock.step("probe"):
            p = toolkit.probe(path)
        duration, width, height, has_audio = p.duration_s, p.width, p.height, p.has_audio
    v = sig.visual
    v.duration_s, v.width, v.height = duration, width, height
    v.aspect_ratio = round(width / height, 4) if width and height else None

    # --- audio and loudness --------------------------------------------------------------------------------
    audio: npt.NDArray[np.float32] = np.zeros(0, dtype=np.float32)
    if path and has_audio:
        with clock.step("decode_audio"):
            audio = toolkit.decode_audio(path)
    loudness = known.loudness_db if known and known.loudness_db else None
    if loudness is None and audio.size and duration:
        with clock.step("loudness"):
            loudness = toolkit.loudness_per_second(audio, duration) or fallback_loudness_per_second(
                audio, duration
            )
    if loudness:
        sig.audio.loudness_first_1s_db = round(loudness[0], 2)
        sig.audio.loudness_mean_db = _mean(loudness)

    # --- transcript ----------------------------------------------------------------------------------------
    transcript: KnownTranscript | None = subject.transcript
    if transcript is not None:
        prov.components["transcript"] = f"reused: {transcript.model or 'stored transcript'}"
    elif audio.size:
        with clock.step("transcribe"):
            transcript = toolkit.transcribe(audio)
        prov.components["transcript"] = (
            transcript.model or toolkit.transcriber_name() or "media.analysis.transcribe"
            if transcript
            else "unavailable: transcriber off (TRANSCRIBER=none) or media.analysis not installed"
        )
    elif path:
        prov.components["transcript"] = "unavailable: no audio track"
    sig.transcript = textsig.transcript_signals(transcript, duration)
    if transcript is not None:
        sig.hook.spoken_first_line = textsig.first_line(transcript, HOOK_WINDOW_S)

    # --- audio shares and tempo ----------------------------------------------------------------------------
    if duration and loudness is not None:
        words = transcript.words if transcript else []
        if transcript is not None:
            sig.audio.speech_share = round(min(textsig.speech_seconds(words, duration) / duration, 1.0), 4)
        speech_secs = {int(w.s) for w in words} | {int(w.e) for w in words}
        loud = [i for i, db in enumerate(loudness) if db > LOUD_DB]
        sig.audio.nonspeech_active_share = round(
            sum(1 for i in loud if i not in speech_secs) / len(loudness), 4
        )
    if audio.size and analyzers.tempo is not None:
        with clock.step("tempo"):
            sig.audio.tempo_bpm = analyzers.tempo.tempo(audio)
        prov.components["tempo"] = analyzers.tempo.name
    prov.components.setdefault("trending_sound", "unavailable: no trending-sound index yet (brief V2)")

    # --- motion and cuts -----------------------------------------------------------------------------------
    motion = known.motion if known and known.motion is not None else None
    cuts = known.cuts if known and known.cuts is not None else None
    if path and duration and (motion is None or cuts is None):
        with clock.step("motion_cuts"):
            mc = toolkit.motion_and_cuts(path, duration)
        if mc is None:
            prov.components["pacing"] = "unavailable: media.analysis.signals not installed"
        else:
            motion, cuts = mc
    if motion:
        v.motion_mean = _mean(motion)
        v.motion_first_3s = _mean(motion[: int(HOOK_WINDOW_S)])
    if cuts is not None and duration:
        pc = sig.pacing
        pc.cut_count = len(cuts)
        pc.cuts_per_10s = round(len(cuts) / duration * 10, 3)
        pc.mean_shot_s = round(duration / (len(cuts) + 1), 3)
        sig.hook.time_to_first_cut_s = round(min(cuts), 3) if cuts else None

    # --- keyframes -----------------------------------------------------------------------------------------
    frames: list[Frame | None] = []
    if path and duration:
        times = keyframe_times(duration, settings.features_keyframes)
        with clock.step("keyframes"):
            frames = frame_grabber(path, times)
        v.keyframe_times = times
        ok = [f for f in frames if f is not None]
        v.brightness_mean = _mean([float(f.mean()) / 255.0 for f in ok])
        if len(ok) >= 2:
            last = frame_grabber(path, [max(duration - 0.05, 0.0)])[0]
            if last is not None and frames[0] is not None:
                sig.pacing.loop_ending = _frame_similarity(frames[0], last) > 0.92

        if analyzers.face is not None and ok:
            with clock.step("faces"):
                faces = [analyzers.face.detect(f) if f is not None else None for f in frames]
            prov.components["face"] = analyzers.face.name
            seen = [r for r in faces if r is not None]
            with_face = [r for r in seen if r.count > 0]
            v.face_present_share = round(len(with_face) / len(seen), 4) if seen else None
            v.face_area_mean = _mean([r.largest_area for r in with_face])
            v.people_count_max = max((r.count for r in seen), default=0)
            first_face = next(
                (t for t, r in zip(times, faces, strict=True) if r is not None and r.count), None
            )
            sig.hook.time_to_first_face_s = first_face

        if analyzers.ocr is not None and ok:
            with clock.step("ocr"):
                texts = [analyzers.ocr.read(f) if f is not None else "" for f in frames]
            prov.components["ocr"] = analyzers.ocr.name
            hook_texts = [t for tm, t in zip(times, texts, strict=True) if tm <= HOOK_WINDOW_S and t]
            sig.hook.onscreen_text_3s = " | ".join(dict.fromkeys(hook_texts)) or None
            n_words = sum(len(textsig.tokens(t)) for t in texts)
            # Words seen per sampled frame, scaled to a per-second rate over the video.
            v.onscreen_words_per_s = round(n_words / len(texts) / max(duration / len(texts), 1.0), 3)

        if analyzers.image is not None and ok:
            with clock.step("image_embedding"):
                idx = [i for i, f in enumerate(frames) if f is not None]
                vecs = analyzers.image.embed([f for f in frames if f is not None])
            prov.components["image_embedding"] = analyzers.image.model
            for i, vec in zip(idx, vecs, strict=True):
                embeddings.append(EmbeddingOut("keyframe", analyzers.image.model, vec, index=i))
            mean = np.mean(np.asarray(vecs, dtype=np.float64), axis=0)
            mean = mean / (np.linalg.norm(mean) or 1.0)
            embeddings.append(EmbeddingOut("video", analyzers.image.model, [float(x) for x in mean]))
    elif not path:
        prov.components["video"] = "unavailable: subject has no video file (metadata only)"

    if audio.size and analyzers.audio is not None:
        with clock.step("audio_embedding"):
            embeddings.append(EmbeddingOut("audio", analyzers.audio.model, analyzers.audio.embed(audio)))
        prov.components["audio_embedding"] = analyzers.audio.model

    # --- caption, posting context, account -----------------------------------------------------------------
    sig.caption = textsig.caption_signals(subject.caption)
    _posting(sig, subject)
    a = sig.account
    a.followers, a.median_views_last20 = subject.followers, subject.median_views_last20
    a.posts_per_week, a.niche = subject.posts_per_week, list(subject.niche)

    # --- labels --------------------------------------------------------------------------------------------
    hook_type: HookType | None = None
    structure: Structure | None = None
    lab_in = LabelInput(
        first_line=sig.hook.spoken_first_line,
        onscreen_text_3s=sig.hook.onscreen_text_3s,
        transcript=transcript.text if transcript else None,
        caption=subject.caption,
        title=subject.title,
        duration_s=duration,
        cut_count=sig.pacing.cut_count,
    )
    if any((lab_in.first_line, lab_in.onscreen_text_3s, lab_in.transcript, lab_in.caption, lab_in.title)):
        with clock.step("labels"):
            labels = labeler.label(lab_in)
        hook_type, structure = labels.hook_type, labels.structure
        sig.hook.hook_type, sig.hook.hook_type_source, sig.hook.payoff = (
            hook_type,
            labels.source,
            labels.payoff,
        )
        sig.pacing.structure = structure
        prov.components["labels"] = labels.source
        prov.llm_input_tokens, prov.llm_output_tokens = labels.input_tokens, labels.output_tokens
        prov.cost_usd["llm"] = round(labels.cost_usd, 6)
    else:
        prov.components["labels"] = "unavailable: no text to label"

    # --- text embeddings -----------------------------------------------------------------------------------
    emb = toolkit.text_embedder()
    texts_to_embed = [
        (kind, t)
        for kind, t in (
            ("transcript", transcript.text if transcript else None),
            ("caption", subject.caption or subject.title),
            ("hook", sig.hook.spoken_first_line or sig.hook.onscreen_text_3s),
        )
        if t
    ]
    if emb is not None and texts_to_embed:
        with clock.step("text_embedding"):
            vecs = emb.embed([t for _, t in texts_to_embed])
        for (kind, _), vec in zip(texts_to_embed, vecs, strict=True):
            embeddings.append(EmbeddingOut(kind, emb.model, vec))
        prov.components["text_embedding"] = emb.model
    elif emb is None:
        prov.components["text_embedding"] = "unavailable: EMBEDDING_MODEL=none or no media.analysis"

    # --- provenance and cost -------------------------------------------------------------------------------
    missing = toolkit.missing()
    if missing:
        prov.components["media.analysis"] = "fallback: missing " + ", ".join(missing)
    prov.extractor_version = EXTRACTOR_VERSION
    prov.timings_s = clock.timings
    prov.embeddings = [
        EmbeddingRef(kind=e.kind, model=e.model, dims=len(e.vector), index=e.index) for e in embeddings
    ]
    cpu = _cpu_seconds() - cpu0
    prov.timings_s["cpu"] = round(cpu, 3)
    prov.cost_usd["compute"] = round(cpu * settings.features_usd_per_cpu_second, 6)
    prov.cost_usd.setdefault("llm", 0.0)
    prov.cost_usd["total"] = round(prov.cost_usd["compute"] + prov.cost_usd["llm"], 6)
    return FeatureRow(signals=sig, hook_type=hook_type, structure=structure, embeddings=embeddings)


def _cpu_seconds() -> float:
    """CPU time of this process (all threads) plus finished children (FFmpeg)."""
    kids = resource.getrusage(resource.RUSAGE_CHILDREN)
    return time.process_time() + kids.ru_utime + kids.ru_stime


def _posting(sig: FeatureSignals, s: SubjectInput) -> None:
    p = sig.posting
    p.platform = s.platform
    if s.posted_at is None:
        return
    tzname = s.timezone or "UTC"
    try:
        tz = zoneinfo.ZoneInfo(tzname)
    except zoneinfo.ZoneInfoNotFoundError:
        tz, tzname = zoneinfo.ZoneInfo("UTC"), "UTC"
    local = s.posted_at.astimezone(tz)
    p.posted_at, p.timezone = s.posted_at.isoformat(), tzname
    p.hour_local, p.weekday_local = local.hour, local.weekday()
    if s.previous_post_at is not None:
        p.days_since_last_post = round((s.posted_at - s.previous_post_at).total_seconds() / 86400, 3)
