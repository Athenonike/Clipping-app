"""Lift labels, as defined in the virality model design (brief V3).

    lift_views    = ln(views_72h + 1) - ln(median views_72h of the creator's last 20 posts + 1)
    lift_shares   = ln(shares per view) - ln(median shares per view)
    lift_installs = ln(installs per 1k views) - ln(median installs per 1k views)
    hit           = lift_views > ln(2)        (at least double the creator's normal)

Rates use small pseudo-counts so a post with zero shares or installs still gets a finite label.
Everything here is pure so it can be tested without a database.
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

LABEL_VERSION = "v1"
HIT_LIFT = math.log(2)
WINDOW_POSTS = 20
MIN_BASELINE_POSTS = 5
MIN_INSTALL_POSTS = 3
LABEL_HORIZON = timedelta(hours=72)


@dataclass(frozen=True)
class BaselinePost:
    platform_post_id: str
    published_at: datetime
    views: int | None
    shares: int | None
    # 'tracked_72h': our own 72 h snapshot. 'platform_lifetime': the platform's current count for an
    # older post, which overstates its 72 h views a little, so lifts against it lean conservative.
    source: str
    is_short_form: bool = True
    installs_per_1k: float | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "id": self.platform_post_id,
            "published_at": self.published_at.isoformat(),
            "views": self.views,
            "shares": self.shares,
            "source": self.source,
            "short": self.is_short_form,
            "installs_per_1k": self.installs_per_1k,
        }

    @classmethod
    def from_json(cls, d: dict[str, Any]) -> BaselinePost:
        return cls(
            platform_post_id=str(d["id"]),
            published_at=datetime.fromisoformat(d["published_at"]),
            views=d.get("views"),
            shares=d.get("shares"),
            source=d.get("source", "platform_lifetime"),
            is_short_form=bool(d.get("short", True)),
            installs_per_1k=d.get("installs_per_1k"),
        )


@dataclass(frozen=True)
class Baseline:
    posts: list[BaselinePost]
    median_views: float | None
    median_share_rate: float | None
    median_installs_per_1k: float | None


def share_rate(shares: int, views: int) -> float:
    return (shares + 0.5) / (views + 1)


def installs_per_1k(installs: int, views: int) -> float:
    return 1000 * (installs + 0.5) / (views + 1)


def select_window(
    posts: Iterable[BaselinePost],
    *,
    as_of: datetime,
    before: datetime | None = None,
    exclude: Iterable[str] = (),
    size: int = WINDOW_POSTS,
) -> list[BaselinePost]:
    """The creator's most recent short-form posts that are at least 72 h old (so their counts are settled),
    published before `before` when given, without the excluded ids, deduplicated, newest first."""
    skip = set(exclude)
    seen: set[str] = set()
    eligible = []
    for p in sorted(posts, key=lambda p: (p.published_at, p.source == "tracked_72h"), reverse=True):
        if p.platform_post_id in skip or p.platform_post_id in seen:
            continue
        if not p.is_short_form or p.views is None:
            continue
        if p.published_at > as_of - LABEL_HORIZON or (before is not None and p.published_at >= before):
            continue
        seen.add(p.platform_post_id)
        eligible.append(p)
    return eligible[:size]


def summarize(window: list[BaselinePost]) -> Baseline:
    views = [p.views for p in window if p.views is not None]
    rates = [share_rate(p.shares, p.views) for p in window if p.shares is not None and p.views is not None]
    installs = [p.installs_per_1k for p in window if p.installs_per_1k is not None]
    return Baseline(
        posts=window,
        median_views=float(statistics.median(views)) if len(views) >= MIN_BASELINE_POSTS else None,
        median_share_rate=float(statistics.median(rates)) if len(rates) >= MIN_BASELINE_POSTS else None,
        median_installs_per_1k=float(statistics.median(installs))
        if len(installs) >= MIN_INSTALL_POSTS
        else None,
    )


@dataclass(frozen=True)
class Label:
    lift_views: float | None
    lift_shares: float | None
    lift_installs: float | None
    is_hit: bool | None


def label(views: int, shares: int | None, installs: int | None, baseline: Baseline) -> Label:
    lift_views = (
        math.log(views + 1) - math.log(baseline.median_views + 1)
        if baseline.median_views is not None
        else None
    )
    lift_shares = (
        math.log(share_rate(shares, views)) - math.log(baseline.median_share_rate)
        if shares is not None and baseline.median_share_rate
        else None
    )
    lift_installs = (
        math.log(installs_per_1k(installs, views)) - math.log(baseline.median_installs_per_1k)
        if installs is not None and baseline.median_installs_per_1k
        else None
    )
    return Label(
        lift_views=lift_views,
        lift_shares=lift_shares,
        lift_installs=lift_installs,
        is_hit=None if lift_views is None else lift_views > HIT_LIFT,
    )
