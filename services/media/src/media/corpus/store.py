"""public_videos writes: upsert API records, label each account's posts against its own baseline, enqueue
feature extraction for new rows."""

from __future__ import annotations

import json
import statistics
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from psycopg import Connection
from psycopg.types.json import Jsonb

from .config import CorpusSettings
from .traits import hook_text, traits_from_text


@dataclass
class PublicRecord:
    platform: str
    platform_video_id: str
    source: str
    niche: str | None
    account_platform_id: str | None
    account_handle: str | None
    url: str | None
    title: str | None
    caption: str | None
    published_at: datetime | None
    duration_s: float | None
    stats: dict[str, Any] = field(default_factory=dict)  # views, likes, comments, account_followers


@dataclass
class Label:
    ratio: float | None
    is_viral: bool | None
    median: float | None
    n_baseline: int


def classify(ratio: float | None, s: CorpusSettings) -> bool | None:
    if ratio is None:
        return None
    if ratio >= s.corpus_viral_ratio:
        return True
    if ratio <= s.corpus_normal_ratio:
        return False
    return None


def baseline_labels(
    posts: list[tuple[str, float | None, datetime | None]], s: CorpusSettings, now: datetime
) -> dict[str, Label]:
    """posts: (id, metric, published_at) for one account. Each post is compared with the median of the
    account's 20 most recent *other* eligible posts (leave-one-out), like a creator's lift in outcome
    tracking. Posts younger than CORPUS_MIN_AGE_DAYS (still gaining views) or older than
    CORPUS_MAX_AGE_DAYS get no label and are not part of anyone's baseline."""
    lo, hi = now - timedelta(days=s.corpus_max_age_days), now - timedelta(days=s.corpus_min_age_days)
    eligible = sorted(
        ((i, m, t) for i, m, t in posts if m is not None and t is not None and lo <= t <= hi),
        key=lambda x: x[2],
        reverse=True,
    )
    out: dict[str, Label] = {i: Label(None, None, None, 0) for i, _, _ in posts}
    for i, m, _ in eligible:
        others = [om for oi, om, _ in eligible if oi != i][:20]
        if len(others) < s.corpus_min_baseline_posts:
            out[i] = Label(None, None, None, len(others))
            continue
        med = float(statistics.median(others))
        ratio = (float(m) + 1.0) / (med + 1.0)
        out[i] = Label(round(ratio, 4), classify(ratio, s), med, len(others))
    return out


def upsert(conn: Connection[Any], r: PublicRecord, ttl_days: int) -> tuple[str, bool]:
    """Insert or refresh one record. Returns (id, inserted). Niche and source keep their first value."""
    derived = traits_from_text(hook_text(r.title, r.caption), r.caption, r.duration_s)
    row = conn.execute(
        """
        insert into public.public_videos
          (platform, platform_video_id, account_platform_id, account_handle, url, title, caption,
           published_at, stats, fetched_at, raw_expires_at, refreshed_at, niche, source, derived)
        values (%s, %s, %s, %s, %s, %s, %s, %s, %s, now(), now() + make_interval(days => %s), now(),
                %s, %s, %s)
        on conflict (platform, platform_video_id) do update set
          account_platform_id = coalesce(excluded.account_platform_id, public_videos.account_platform_id),
          account_handle = coalesce(excluded.account_handle, public_videos.account_handle),
          url = excluded.url, title = excluded.title, caption = excluded.caption,
          published_at = excluded.published_at, stats = public_videos.stats || excluded.stats,
          fetched_at = now(), raw_expires_at = excluded.raw_expires_at, refreshed_at = now(),
          purged_at = null,
          niche = coalesce(public_videos.niche, excluded.niche),
          source = coalesce(public_videos.source, excluded.source),
          derived = excluded.derived
        returning id, (xmax = 0) as inserted""",
        (
            r.platform,
            r.platform_video_id,
            r.account_platform_id,
            r.account_handle,
            r.url,
            r.title,
            r.caption,
            r.published_at,
            Jsonb({k: v for k, v in r.stats.items() if v is not None}),
            ttl_days,
            r.niche,
            r.source,
            Jsonb(derived),
        ),
    ).fetchone()
    assert row is not None
    return str(row[0]), bool(row[1])


def relabel_account(conn: Connection[Any], platform: str, account_id: str, s: CorpusSettings) -> int:
    """Recompute view_ratio / is_viral for every unpurged stored post of one account.
    Returns the number of posts labelled."""
    rows = conn.execute(
        "select id, stats, published_at, now() from public.public_videos"
        " where platform = %s and account_platform_id = %s and purged_at is null",
        (platform, account_id),
    ).fetchall()
    if not rows:
        return 0
    now = rows[0][3]
    # Views where every post has them; otherwise (Instagram accounts without view_count) likes.
    metric = "views" if all(r[1].get("views") is not None for r in rows) else "likes"
    labels = baseline_labels([(str(r[0]), r[1].get(metric), r[2]) for r in rows], s, now)
    n = 0
    for pid, lab in labels.items():
        conn.execute(
            "update public.public_videos set view_ratio = %s, is_viral = %s,"
            " stats = stats || %s where id = %s",
            (
                lab.ratio,
                lab.is_viral,
                Jsonb(
                    {"account_median_views": lab.median, "ratio_metric": metric, "baseline_n": lab.n_baseline}
                ),
                pid,
            ),
        )
        n += lab.is_viral is not None
    return n


def enqueue_features(conn: Connection[Any], public_video_id: str) -> None:
    conn.execute(
        "select public.enqueue_job('extract.features', %s::jsonb, null, now(), %s)",
        (
            json.dumps({"subject_type": "public_video", "subject_id": public_video_id}),
            f"extract.features:public_video:{public_video_id}",
        ),
    )
