"""Account vetting score (build plan, "Creator network, vetting, payouts and fraud").

Pure functions: given a connected account's recent posts, return metrics, a tier (a, b, c,
rejected, or unvetted when there isn't enough data) and a bot-risk score in [0, 1]. The job in
handlers/vetting.py fetches the data and stores the result in account_vetting.

Thresholds are starting values, kept together in VettingConfig so they can be tuned once real
creators come through. Not yet included (needs data we don't pull yet): audience country/age
split against tier norms, follower growth spikes, and the LLM pass over comments for bot-like
text. comment_bot_share is accepted so that pass can plug in without changing the scoring.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Literal

Tier = Literal["a", "b", "c", "rejected", "unvetted"]


@dataclass(frozen=True)
class PostStat:
    posted_at: datetime
    views: int | None
    likes: int = 0
    comments: int = 0
    shares: int = 0


@dataclass(frozen=True)
class VettingConfig:
    window_days: int = 90
    min_posts: int = 3
    # Median views per post for each tier.
    tier_a_views: float = 20_000
    tier_b_views: float = 3_000
    tier_c_views: float = 300
    # A and B also need real engagement; below this they drop one tier.
    min_engagement_for_ab: float = 0.01
    # Bot risk at or above this rejects the account outright.
    reject_bot_risk: float = 0.6
    # Engagement (likes + comments + shares) / views outside this band looks bought.
    suspicious_high_engagement: float = 0.25
    suspicious_low_engagement: float = 0.005
    # One post with this many times the median views, and much weaker engagement, looks bought.
    spike_ratio: float = 20.0
    # Accounts with many followers but almost no views per follower look like bought followers.
    low_views_per_follower: float = 0.01
    big_account_followers: int = 10_000


@dataclass
class VettingResult:
    tier: Tier
    bot_risk: float
    metrics: dict[str, Any] = field(default_factory=dict)


def _engagement(p: PostStat) -> float | None:
    if not p.views:
        return None
    return (p.likes + p.comments + p.shares) / p.views


def score_account(
    posts: list[PostStat],
    follower_count: int | None,
    now: datetime,
    comment_bot_share: float | None = None,
    cfg: VettingConfig | None = None,
) -> VettingResult:
    cfg = cfg or VettingConfig()
    window = [
        p for p in posts if p.posted_at >= now - timedelta(days=cfg.window_days) and p.views is not None
    ]
    window.sort(key=lambda p: p.posted_at)
    flags: list[str] = []
    metrics: dict[str, Any] = {
        "posts_in_window": len(window),
        "window_days": cfg.window_days,
        "followers": follower_count,
    }

    if len(window) < cfg.min_posts:
        flags.append("too_few_posts")
        metrics["flags"] = flags
        return VettingResult(tier="unvetted", bot_risk=0.0, metrics=metrics)

    views = [float(p.views or 0) for p in window]
    median_views = statistics.median(views)
    ers = [e for e in (_engagement(p) for p in window) if e is not None]
    er = statistics.median(ers) if ers else 0.0
    span_days = max((window[-1].posted_at - window[0].posted_at).total_seconds() / 86400, 1.0)
    gaps = [
        (b.posted_at - a.posted_at).total_seconds() / 86400 for a, b in zip(window, window[1:], strict=False)
    ]
    gap_cv = (
        statistics.pstdev(gaps) / statistics.mean(gaps)
        if len(gaps) >= 2 and statistics.mean(gaps) > 0
        else None
    )
    max_post = max(window, key=lambda p: p.views or 0)
    spike = (max_post.views or 0) / median_views if median_views > 0 else 0.0
    vpf = median_views / follower_count if follower_count else None

    metrics.update(
        median_views=median_views,
        engagement_rate=er,
        posts_per_week=len(window) / (span_days / 7),
        posting_gap_cv=gap_cv,
        max_to_median_views=spike,
        views_per_follower=vpf,
    )

    # Bot risk: independent signals combined as 1 - prod(1 - s).
    signals: dict[str, float] = {}
    if er > cfg.suspicious_high_engagement:
        signals["engagement_too_high"] = min(
            1.0, (er - cfg.suspicious_high_engagement) / cfg.suspicious_high_engagement
        )
    if er < cfg.suspicious_low_engagement and median_views >= cfg.tier_c_views:
        signals["engagement_too_low"] = min(
            1.0, 0.4 + (cfg.suspicious_low_engagement - er) / cfg.suspicious_low_engagement
        )
    spike_er = _engagement(max_post)
    if spike >= cfg.spike_ratio and spike_er is not None and er > 0 and spike_er < 0.3 * er:
        signals["view_spike_without_engagement"] = 0.6
    if (
        vpf is not None
        and follower_count is not None
        and follower_count >= cfg.big_account_followers
        and vpf < cfg.low_views_per_follower
    ):
        signals["followers_without_views"] = 0.5
    if comment_bot_share is not None and comment_bot_share > 0:
        signals["bot_like_comments"] = min(1.0, comment_bot_share)
    remaining = 1.0
    for s in signals.values():
        remaining *= 1.0 - s
    bot_risk = round(1.0 - remaining, 4)
    flags.extend(signals)
    metrics["bot_signals"] = signals

    tier: Tier
    if bot_risk >= cfg.reject_bot_risk:
        tier = "rejected"
        flags.append("bot_risk")
    elif median_views >= cfg.tier_a_views:
        tier = "a"
    elif median_views >= cfg.tier_b_views:
        tier = "b"
    elif median_views >= cfg.tier_c_views:
        tier = "c"
    else:
        tier = "rejected"
        flags.append("low_reach")
    if tier in ("a", "b") and er < cfg.min_engagement_for_ab:
        tier = "b" if tier == "a" else "c"
        flags.append("low_engagement")

    metrics["flags"] = flags
    return VettingResult(tier=tier, bot_risk=bot_risk, metrics=metrics)
