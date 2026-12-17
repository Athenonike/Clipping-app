"""Pattern-library jobs (virality brief V2): corpus.collect, corpus.refresh, build.patterns."""

from __future__ import annotations

import logging
from typing import Any

import psycopg
from clipping_contracts.models import BuildPatternsPayload, CorpusCollectPayload, CorpusRefreshPayload

from .. import corpus
from ..config import get_settings
from ..corpus.build import build_patterns
from ..corpus.collect import collect_instagram, collect_youtube
from ..corpus.collect_apify import collect_instagram_scraper
from ..corpus.niches import NICHES, get_niche
from ..corpus.patterns import MiningParams
from ..corpus.refresh import refresh
from ..corpus.writeup import get_writer
from . import JobContext, PermanentError, handler

log = logging.getLogger("media.corpus")


def _ledger_conn() -> psycopg.Connection[Any]:
    # Separate autocommit connection: API calls stay logged even if the job's transaction rolls back.
    return psycopg.connect(get_settings().database_url, autocommit=True)


@handler("corpus.collect")
def collect(payload: CorpusCollectPayload, ctx: JobContext) -> dict[str, Any]:
    s = corpus.get_corpus_settings()
    platform = str(getattr(payload.platform, "value", payload.platform))
    via = str(getattr(payload.via, "value", payload.via) or "official")
    if via == "apify" and platform != "instagram":
        raise PermanentError("via=apify is only for instagram")
    try:
        niches = [get_niche(payload.niche)] if payload.niche else list(NICHES.values())
    except KeyError as exc:
        raise PermanentError(str(exc)) from exc
    with _ledger_conn() as lc:
        led = corpus.ledger(lc, s, payload.max_units)
        try:
            if via == "apify":
                res = collect_instagram_scraper(
                    ctx.conn, corpus.scraper_client(s, led), s, niches, heartbeat=ctx.heartbeat
                )
            elif platform == "youtube":
                res = collect_youtube(ctx.conn, corpus.youtube_client(s, led), s, niches, ctx.heartbeat)
            else:
                res = collect_instagram(
                    ctx.conn, corpus.instagram_client(s, led), s, niches, heartbeat=ctx.heartbeat
                )
        except corpus.NotConfigured as exc:
            raise PermanentError(str(exc)) from exc
    log.info("corpus.collect %s via %s: %s", platform, via, res.as_dict())
    return {"platform": platform, "via": via, "units": led.spent, **res.as_dict()}


@handler("corpus.refresh")
def refresh_job(payload: CorpusRefreshPayload, ctx: JobContext) -> dict[str, Any]:
    s = corpus.get_corpus_settings()
    with _ledger_conn() as lc:
        led = corpus.ledger(lc, s)
        yt = ig = None
        try:
            yt = corpus.youtube_client(s, led)
        except corpus.NotConfigured:
            log.warning("corpus.refresh: no YouTube key; due YouTube rows will be purged at expiry")
        try:
            ig = corpus.instagram_client(s, led)
        except corpus.NotConfigured:
            log.warning("corpus.refresh: no Instagram token; due Instagram rows will be purged at expiry")
        res = refresh(ctx.conn, s, yt, ig, payload.limit or 5000, ctx.heartbeat)
    return {"units": led.spent, **res.as_dict()}


@handler("build.patterns")
def build_job(payload: BuildPatternsPayload, ctx: JobContext) -> dict[str, Any]:
    s = corpus.get_corpus_settings()
    p = MiningParams(min_support=payload.min_support or 15, bootstrap=payload.bootstrap or 400)
    summary = build_patterns(ctx.conn, get_writer(s), p)
    return {"build_id": summary["build_id"], "patterns": summary["patterns"], "scopes": summary["scopes"]}
