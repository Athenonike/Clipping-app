"""Creator baselines: the median 72 h views of an account's last 20 short-form posts.

Two kinds of row go into the append-only creator_baselines table:
  * 'daily'  - recomputed every day per connected account from the platform's list of recent posts,
               with our own 72 h snapshots substituted wherever we tracked the post.
  * 'label'  - the exact window one post's label was computed against: the daily candidates published before
               that post, without it. post_outcomes.baseline_id points at this row.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .accounts import Account, CredentialStore
from .labels import Baseline, BaselinePost, installs_per_1k, select_window, summarize
from .platforms import PlatformClient

FETCH_RECENT = 40
DAILY_MAX_AGE = timedelta(hours=36)
METHOD = "median_last_20_short_form_ge_72h"


def tracked_posts(conn: psycopg.Connection[Any], account_id: UUID) -> list[BaselinePost]:
    """Posts we tracked ourselves on this account, with their true 72 h views and installs."""
    with conn.cursor(row_factory=dict_row) as cur:
        rows = cur.execute(
            """
            select p.platform_post_id, p.posted_at, s.views, s.shares,
                   (select count(*) from public.conversion_events c
                     where c.event_type = 'install'
                       and (c.post_id = p.id or (c.post_id is null and c.assignment_id = p.assignment_id))
                       and c.occurred_at >= p.posted_at
                       and c.occurred_at < p.posted_at + interval '72 hours') as installs
            from public.posts p
            join public.metric_snapshots s on s.post_id = p.id and s.horizon = '72h'
            where p.social_account_id = %s and p.platform_post_id is not null and p.posted_at is not null
            """,
            (account_id,),
        ).fetchall()
    return [
        BaselinePost(
            platform_post_id=r["platform_post_id"],
            published_at=r["posted_at"],
            views=r["views"],
            shares=r["shares"],
            source="tracked_72h",
            installs_per_1k=installs_per_1k(r["installs"], r["views"]) if r["views"] is not None else None,
        )
        for r in rows
    ]


def compute_daily(
    conn: psycopg.Connection[Any],
    account: Account,
    client: PlatformClient,
    store: CredentialStore,
    now: datetime,
) -> UUID:
    recent = store.call(account, client, lambda creds: client.list_recent_posts(creds, FETCH_RECENT))
    tracked = {p.platform_post_id: p for p in tracked_posts(conn, account.id)}
    candidates: list[BaselinePost] = []
    for r in recent:
        t = tracked.pop(r.platform_post_id, None)
        candidates.append(
            BaselinePost(
                t.platform_post_id,
                r.published_at,
                t.views,
                t.shares,
                t.source,
                r.is_short_form,
                t.installs_per_1k,
            )
            if t is not None
            else BaselinePost(
                r.platform_post_id, r.published_at, r.views, r.shares, "platform_lifetime", r.is_short_form
            )
        )
    candidates.extend(tracked.values())  # older tracked posts beyond the platform's recent list
    baseline = summarize(select_window(candidates, as_of=now))
    row_id = _insert(
        conn, account, baseline, {"purpose": "daily", "candidates": [p.to_json() for p in candidates]}, now
    )
    conn.execute("update public.social_accounts set last_synced_at = %s where id = %s", (now, account.id))
    return row_id


def latest_daily(
    conn: psycopg.Connection[Any], account_id: UUID, now: datetime
) -> tuple[UUID, list[BaselinePost]] | None:
    row = conn.execute(
        """
        select id, details from public.creator_baselines
        where social_account_id = %s and details ->> 'purpose' = 'daily' and computed_at > %s
        order by computed_at desc limit 1
        """,
        (account_id, now - DAILY_MAX_AGE),
    ).fetchone()
    if row is None:
        return None
    return row[0], [BaselinePost.from_json(d) for d in row[1].get("candidates", [])]


def label_baseline(
    conn: psycopg.Connection[Any],
    account: Account,
    candidates: list[BaselinePost],
    *,
    daily_id: UUID,
    post_id: UUID,
    platform_post_id: str,
    posted_at: datetime,
    now: datetime,
) -> tuple[UUID, Baseline]:
    window = select_window(candidates, as_of=now, before=posted_at, exclude=[platform_post_id])
    baseline = summarize(window)
    row_id = _insert(
        conn,
        account,
        baseline,
        {"purpose": "label", "post_id": str(post_id), "from_daily": str(daily_id)},
        now,
    )
    return row_id, baseline


def _insert(
    conn: psycopg.Connection[Any],
    account: Account,
    baseline: Baseline,
    details: dict[str, Any],
    now: datetime,
) -> UUID:
    details = {
        **details,
        "method": METHOD,
        "window": [p.to_json() for p in baseline.posts],
        "sources": {
            s: sum(p.source == s for p in baseline.posts) for s in ("tracked_72h", "platform_lifetime")
        },
    }
    row = conn.execute(
        """
        insert into public.creator_baselines
          (org_id, social_account_id, computed_at, window_posts, median_views_72h,
           median_shares_per_view, median_installs_per_1k, details)
        values (%s, %s, %s, %s, %s, %s, %s, %s) returning id
        """,
        (
            account.org_id,
            account.id,
            now,
            len(baseline.posts),
            baseline.median_views,
            baseline.median_share_rate,
            baseline.median_installs_per_1k,
            Jsonb(details),
        ),
    ).fetchone()
    assert row is not None
    return UUID(str(row[0]))
