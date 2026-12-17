"""Job handlers for outcome tracking (virality brief V3).

    pull.metrics      one snapshot of a post at one horizon (1h, 24h, 72h); the 72h one queues compute.outcome
    compute.outcome   lift and hit label for one post against its creator's baseline
    compute.baseline  daily baseline for one connected account

The sweep (media-outcomes sweep) decides what is due and enqueues these.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from clipping_contracts.models import ComputeBaselinePayload, ComputeOutcomePayload, PullMetricsPayload
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from ..config import Settings, get_settings
from ..handlers import JobContext, PermanentError, handler
from . import baselines
from .accounts import Account, CredentialStore, load_account
from .labels import LABEL_HORIZON, LABEL_VERSION, label
from .platforms import PlatformClient, PlatformError, PostNotFound, client_for
from .platforms.fake import FakeClient

HORIZON_HOURS = {"1h": 1, "6h": 6, "24h": 24, "72h": 72, "7d": 168}

# Swappable in tests.
clients: Callable[[str, Settings], PlatformClient] = client_for
clock: Callable[[], datetime] = lambda: datetime.now(UTC)  # noqa: E731


def _client(account: Account, settings: Settings) -> PlatformClient:
    # Accounts the creator portal connects in mock mode get fake data even when real APIs are on.
    if account.is_mock:
        return FakeClient(account.platform)
    return clients(account.platform, settings)


def _post(ctx: JobContext, post_id: UUID) -> dict[str, Any]:
    with ctx.conn.cursor(row_factory=dict_row) as cur:
        row = cur.execute(
            """
            select id, org_id, assignment_id, social_account_id, platform::text as platform, url,
                   platform_post_id, posted_at, publish_status::text as publish_status
            from public.posts where id = %s
            """,
            (post_id,),
        ).fetchone()
    if row is None:
        raise PermanentError(f"post {post_id} not found")
    return row


def _account(ctx: JobContext, post: dict[str, Any]) -> Account:
    if post["social_account_id"] is None:
        raise PermanentError(
            f"post {post['id']} has no connected social account; its metrics need a screenshot"
        )
    account = load_account(ctx.conn, post["social_account_id"])
    if account is None:
        raise PermanentError(f"social account {post['social_account_id']} not found")
    return account


def _enqueue(ctx: JobContext, type_: str, payload: dict[str, Any], org_id: UUID | None, dedupe: str) -> None:
    ctx.conn.execute(
        "select public.enqueue_job(%s, %s::jsonb, %s, now(), %s)",
        (type_, json.dumps(payload), org_id, dedupe),
    )


@handler("pull.metrics")
def pull_metrics(payload: PullMetricsPayload, ctx: JobContext) -> dict[str, Any]:
    settings = get_settings()
    horizon = payload.horizon.value
    post = _post(ctx, payload.post_id)
    if post["publish_status"] != "published":
        raise PermanentError(f"post {post['id']} is {post['publish_status']}, not published")
    exists = ctx.conn.execute(
        "select id from public.metric_snapshots where post_id = %s and horizon = %s", (post["id"], horizon)
    ).fetchone()
    if exists:
        return {"snapshot_id": str(exists[0]), "skipped": "already captured"}

    account = _account(ctx, post)
    client = _client(account, settings)
    store = CredentialStore(settings, clock)

    platform_post_id = post["platform_post_id"]
    if not platform_post_id:
        if not post["url"]:
            raise PermanentError(f"post {post['id']} has neither a platform post id nor a URL")
        platform_post_id = store.call(account, client, lambda c: client.resolve_url(c, post["url"]))
        if not platform_post_id:
            raise PermanentError(f"could not find {post['url']} on {post['platform']} account {account.id}")
        ctx.conn.execute(
            "update public.posts set platform_post_id = %s where id = %s", (platform_post_id, post["id"])
        )

    try:
        m = store.call(account, client, lambda c: client.fetch_post(c, platform_post_id))
    except PostNotFound as exc:
        raise PermanentError(f"post {post['id']} is gone or private on {post['platform']}: {exc}") from exc

    posted_at = post["posted_at"] or m.published_at
    if post["posted_at"] is None and m.published_at is not None:
        ctx.conn.execute("update public.posts set posted_at = %s where id = %s", (m.published_at, post["id"]))
    if horizon == "72h" and m.views is None:
        # Instagram insights can lag; retry later rather than write a label input without views.
        raise PlatformError(f"{post['platform']} has not reported views for post {post['id']} yet")

    now = clock()
    hours_after = (now - posted_at).total_seconds() / 3600 if posted_at else None
    row = ctx.conn.execute(
        """
        insert into public.metric_snapshots
          (org_id, post_id, horizon, captured_at, views, reach, likes, comments, shares, saves,
           avg_watch_s, completion_rate, skip_rate_3s, source, raw)
        values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'api', %s)
        on conflict (post_id, horizon) where horizon is not null do nothing
        returning id
        """,
        (
            post["org_id"],
            post["id"],
            horizon,
            now,
            m.views,
            m.reach,
            m.likes,
            m.comments,
            m.shares,
            m.saves,
            m.avg_watch_s,
            m.completion_rate,
            m.skip_rate_3s,
            Jsonb({"hours_after_post": hours_after, "platform_post_id": platform_post_id, "platform": m.raw}),
        ),
    ).fetchone()
    if horizon == "72h":
        _enqueue(
            ctx,
            "compute.outcome",
            {"post_id": str(post["id"])},
            post["org_id"],
            f"compute.outcome:{post['id']}",
        )
    return {"snapshot_id": str(row[0]) if row else None, "views": m.views, "hours_after_post": hours_after}


@handler("compute.baseline")
def compute_baseline(payload: ComputeBaselinePayload, ctx: JobContext) -> dict[str, Any]:
    settings = get_settings()
    account = load_account(ctx.conn, payload.social_account_id)
    if account is None:
        raise PermanentError(f"social account {payload.social_account_id} not found")
    client = _client(account, settings)
    row_id = baselines.compute_daily(ctx.conn, account, client, CredentialStore(settings, clock), clock())
    return {"baseline_id": str(row_id)}


@handler("compute.outcome")
def compute_outcome(payload: ComputeOutcomePayload, ctx: JobContext) -> dict[str, Any]:
    settings = get_settings()
    post = _post(ctx, payload.post_id)
    done = ctx.conn.execute(
        "select id from public.post_outcomes where post_id = %s and label_version = %s limit 1",
        (post["id"], LABEL_VERSION),
    ).fetchone()
    if done:
        return {"outcome_id": str(done[0]), "skipped": "already labeled"}
    if post["posted_at"] is None or not post["platform_post_id"]:
        raise PermanentError(f"post {post['id']} has no posted_at or platform post id")
    snap = ctx.conn.execute(
        "select views, shares from public.metric_snapshots where post_id = %s and horizon = '72h'",
        (post["id"],),
    ).fetchone()
    if snap is None or snap[0] is None:
        raise PermanentError(f"post {post['id']} has no 72h views yet")
    views, shares = int(snap[0]), snap[1]
    installs_row = ctx.conn.execute(
        """
        select count(*) from public.conversion_events
        where event_type = 'install'
          and (post_id = %s or (post_id is null and assignment_id = %s))
          and occurred_at >= %s and occurred_at < %s
        """,
        (post["id"], post["assignment_id"], post["posted_at"], post["posted_at"] + LABEL_HORIZON),
    ).fetchone()
    installs = int(installs_row[0]) if installs_row else 0

    account = _account(ctx, post)
    now = clock()
    daily = baselines.latest_daily(ctx.conn, account.id, now)
    if daily is None:
        client = _client(account, settings)
        baselines.compute_daily(ctx.conn, account, client, CredentialStore(settings, clock), now)
        daily = baselines.latest_daily(ctx.conn, account.id, now)
        assert daily is not None
    daily_id, candidates = daily
    baseline_id, baseline = baselines.label_baseline(
        ctx.conn,
        account,
        candidates,
        daily_id=daily_id,
        post_id=post["id"],
        platform_post_id=post["platform_post_id"],
        posted_at=post["posted_at"],
        now=now,
    )
    lab = label(views, shares, installs, baseline)
    row = ctx.conn.execute(
        """
        insert into public.post_outcomes
          (org_id, post_id, baseline_id, horizon, views, lift_views, lift_shares, lift_installs, is_hit,
           label_version, computed_at)
        values (%s, %s, %s, '72h', %s, %s, %s, %s, %s, %s, %s) returning id
        """,
        (
            post["org_id"],
            post["id"],
            baseline_id,
            views,
            lab.lift_views,
            lab.lift_shares,
            lab.lift_installs,
            lab.is_hit,
            LABEL_VERSION,
            now,
        ),
    ).fetchone()
    assert row is not None
    return {
        "outcome_id": str(row[0]),
        "lift_views": lab.lift_views,
        "is_hit": lab.is_hit,
        "baseline_posts": len(baseline.posts),
        "hours_after_post": (now - post["posted_at"]) / timedelta(hours=1),
    }
