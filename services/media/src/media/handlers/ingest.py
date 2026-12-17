"""ingest.video (workstream 2): normalize, thumbnail, transcribe and analyse an uploaded source video.

    uploaded --ingest.video--> processing --(this job)--> transcript + analysis written, find.moments queued

Normalization (the slow FFmpeg encode) runs in parallel with transcription and the signal passes.
"""

from __future__ import annotations

import logging
import os
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from clipping_contracts.models import IngestVideoPayload
from psycopg.types.json import Jsonb

from .. import storage
from ..analysis import ffmpeg, normalize, signals
from ..analysis.ffmpeg import MediaError, Probe
from ..analysis.transcribe import Transcriber, Transcript, get_transcriber
from ..config import Settings, get_settings
from . import JobContext, PermanentError, handler

log = logging.getLogger("media.ingest")

ANALYSIS_VERSION = 1


@dataclass
class IngestResult:
    probe: Probe
    normalized_path: str
    thumbnail_paths: list[str]
    transcript: Transcript
    loudness_db: list[float]
    motion: list[float]
    cuts: list[float]
    timings: dict[str, float] = field(default_factory=dict)

    @property
    def shots(self) -> list[tuple[float, float]]:
        return signals.shots_from_cuts(self.cuts, self.probe.duration_s)

    def analysis_json(self, thumbnail_keys: list[str]) -> dict[str, Any]:
        return {
            "version": ANALYSIS_VERSION,
            "probe": self.probe.as_json(),
            "shots": [[round(a, 3), round(b, 3)] for a, b in self.shots],
            "cuts": self.cuts,
            "loudness_db": self.loudness_db,
            "motion": self.motion,
            "thumbnails": thumbnail_keys,
            "has_speech": bool(self.transcript.words),
            "timings": {k: round(v, 2) for k, v in self.timings.items()},
        }


def _timed(timings: dict[str, float], name: str, fn: Any, *args: Any, **kw: Any) -> Any:
    t0 = time.monotonic()
    try:
        return fn(*args, **kw)
    finally:
        timings[name] = time.monotonic() - t0


def analyze_file(
    src: str, workdir: str, transcriber: Transcriber, *, max_seconds: float = 1800, preset: str = "veryfast"
) -> IngestResult:
    """Everything ingest computes from a local file. No database or storage access."""
    timings: dict[str, float] = {}
    p = _timed(timings, "probe", ffmpeg.probe, src)
    if p.duration_s > max_seconds:
        raise MediaError(f"video is {p.duration_s:.0f}s long; the limit is {max_seconds:.0f}s")
    if p.duration_s < 1:
        raise MediaError("video is shorter than one second")

    out = os.path.join(workdir, "normalized.mp4")

    def audio_track() -> tuple[list[float], Transcript]:
        if not p.has_audio:
            return [signals.SILENCE_DB] * max(1, int(p.duration_s + 0.999)), transcriber.transcribe(
                signals.decode_audio_empty()
            )
        audio = _timed(timings, "decode_audio", signals.decode_audio, src)
        loud = signals.loudness_per_second(audio, p.duration_s)
        return loud, _timed(timings, "transcribe", transcriber.transcribe, audio)

    t0 = time.monotonic()
    with ThreadPoolExecutor(max_workers=3) as pool:
        f_norm = pool.submit(_timed, timings, "normalize", normalize.normalize, src, out, p, preset=preset)
        f_audio = pool.submit(audio_track)
        f_vis = pool.submit(_timed, timings, "visual", signals.visual_signals, src, p.duration_s)
        loudness, transcript = f_audio.result()
        vis = f_vis.result()
        f_norm.result()
    timings["parallel_wall"] = time.monotonic() - t0

    thumbs: list[str] = []
    for i, at in enumerate(normalize.thumbnail_times(p.duration_s)):
        path = os.path.join(workdir, f"thumb-{i}.jpg")
        _timed(timings, f"thumb_{i}", normalize.thumbnail, out, path, at)
        thumbs.append(path)

    return IngestResult(
        probe=p,
        normalized_path=out,
        thumbnail_paths=thumbs,
        transcript=transcript,
        loudness_db=loudness,
        motion=vis.motion,
        cuts=vis.cuts,
        timings=timings,
    )


def _mark_failed(ctx: JobContext, source_video_id: UUID, message: str) -> None:
    ctx.conn.rollback()
    ctx.conn.execute(
        "update public.source_videos set status = 'failed', error = %s where id = %s",
        (message[:2000], source_video_id),
    )
    ctx.conn.commit()


@handler("ingest.video")
def ingest_video(payload: IngestVideoPayload, ctx: JobContext) -> None:
    settings = get_settings()
    vid = payload.source_video_id
    row = ctx.conn.execute(
        "select org_id, r2_key, status::text from public.source_videos where id = %s for update", (vid,)
    ).fetchone()
    if row is None:
        raise PermanentError(f"source video {vid} not found")
    org_id, r2_key, status = row
    if ctx.org_id is not None and org_id != ctx.org_id:
        raise PermanentError("job org does not match the source video's org")
    if status == "pending_upload":
        raise PermanentError("upload was never completed")
    ctx.conn.execute(
        "update public.source_videos set status = 'processing', error = null where id = %s", (vid,)
    )
    ctx.conn.commit()  # visible to the dashboard while we work

    try:
        run_ingest(ctx, settings, vid, str(org_id), r2_key)
    except MediaError as exc:
        _mark_failed(ctx, vid, str(exc))
        raise PermanentError(str(exc)) from exc
    except Exception as exc:
        ctx.conn.rollback()
        ctx.conn.execute(
            "update public.source_videos set error = %s where id = %s", (f"retrying: {exc}"[:2000], vid)
        )
        ctx.conn.commit()
        raise


def run_ingest(ctx: JobContext, settings: Settings, vid: UUID, org_id: str, r2_key: str) -> None:
    transcriber = get_transcriber(settings.transcriber, settings.whisper_model, settings.whisper_compute_type)
    with tempfile.TemporaryDirectory(prefix="ingest-") as tmp:
        src = os.path.join(tmp, "source" + (os.path.splitext(r2_key)[1] or ".bin"))
        storage.download(r2_key, src, settings)
        ctx.heartbeat()
        res = analyze_file(
            src,
            tmp,
            transcriber,
            max_seconds=settings.max_source_seconds,
            preset=settings.normalize_preset,
        )
        ctx.heartbeat()
        norm_key = storage.R2Key.normalized(org_id, str(vid))
        storage.upload(res.normalized_path, norm_key, "video/mp4", settings)
        thumb_keys = []
        for i, path in enumerate(res.thumbnail_paths):
            key = storage.R2Key.thumbnail(org_id, str(vid), i)
            storage.upload(path, key, "image/jpeg", settings)
            thumb_keys.append(key)

    p = res.probe
    ctx.conn.execute(
        """update public.source_videos
              set duration_s = %s, width = %s, height = %s, fps = %s,
                  normalized_r2_key = %s, thumbnail_r2_key = %s, analysis = %s, error = null
            where id = %s""",
        (
            round(p.duration_s, 3),
            p.width,
            p.height,
            round(p.fps, 3),
            norm_key,
            thumb_keys[len(thumb_keys) // 2] if thumb_keys else None,
            Jsonb(res.analysis_json(thumb_keys)),
            vid,
        ),
    )
    t = res.transcript
    ctx.conn.execute(
        """insert into public.transcripts (org_id, source_video_id, language, text, words, model)
           values (%s, %s, %s, %s, %s, %s)
           on conflict (source_video_id) do update
              set language = excluded.language, text = excluded.text, words = excluded.words,
                  model = excluded.model""",
        (org_id, vid, t.language, t.text, Jsonb(t.words_json()), t.model),
    )
    ctx.conn.execute(
        "select public.enqueue_job('find.moments', %s, %s, now(), %s)",
        (Jsonb({"source_video_id": str(vid)}), org_id, f"find.moments:{vid}"),
    )
    log.info("ingested %s: %.0fs, %d words, %d shots, timings %s", vid, p.duration_s,
             len(t.words), len(res.shots), res.timings)  # fmt: skip
