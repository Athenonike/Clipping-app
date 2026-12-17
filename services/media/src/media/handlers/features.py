"""extract.features job (virality brief V1): load the subject, download its video, extract, save."""

from __future__ import annotations

import logging
import os
import tempfile
from collections.abc import Callable

from clipping_contracts.models import ExtractFeaturesPayload

from .. import storage
from ..features import Extractor
from ..features.store import SubjectNotFound, load_subject, save
from . import JobContext, PermanentError, handler

log = logging.getLogger("media.features")

_extractor: Extractor | None = None
# Tests swap these.
extractor_factory: Callable[[], Extractor] = Extractor.from_env
download: Callable[[str, str], None] = lambda key, path: storage.download(key, path)  # noqa: E731


def _get_extractor() -> Extractor:
    global _extractor
    if _extractor is None:
        _extractor = extractor_factory()
    return _extractor


@handler("extract.features")
def extract_features(payload: ExtractFeaturesPayload, ctx: JobContext) -> dict[str, object]:
    subject_type = str(getattr(payload.subject_type, "value", payload.subject_type))
    subject_id = str(payload.subject_id)
    try:
        loaded = load_subject(ctx.conn, subject_type, subject_id)
    except SubjectNotFound as exc:
        raise PermanentError(str(exc)) from exc
    si = loaded.input
    if ctx.org_id is not None and si.org_id is not None and str(ctx.org_id) != si.org_id:
        raise PermanentError(f"{subject_type} {subject_id} does not belong to the job's org")

    ext = _get_extractor()
    with tempfile.TemporaryDirectory(prefix="features-") as tmp:
        if loaded.r2_key:
            path = os.path.join(tmp, "video" + os.path.splitext(loaded.r2_key)[1])
            download(loaded.r2_key, path)
            si.video_path = path
            ctx.heartbeat()
        row = ext.run(si)
    feature_id = save(ctx.conn, si, row)
    log.info(
        "features %s %s: hook=%s structure=%s embeddings=%d cost=$%.5f",
        subject_type,
        subject_id,
        row.hook_type,
        row.structure,
        len(row.embeddings),
        row.cost_usd,
    )
    return {
        "video_features_id": feature_id,
        "extractor_version": row.signals.provenance.extractor_version,
        "hook_type": row.hook_type,
        "structure": row.structure,
        "embeddings": len(row.embeddings),
        "cost_usd": row.cost_usd,
    }
