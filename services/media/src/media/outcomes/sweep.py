# ruff: noqa: E501, S608 - SQL text; only module constants are interpolated, values are bound parameters.
"""Decides which outcome jobs are due and enqueues them. Safe to run as often as you like: every job has a
dedupe key, already-captured work is skipped, and keys whose last job failed recently are left alone.

    media-outcomes sweep              one pass, then exit (run from cron every 10-15 minutes)
    media-outcomes sweep --loop 600   keep sweeping every 600 s (run as its own process)

Each pass:
  1. pull.metrics for every published post on a connected account whose 1h / 24h / 72h snapshot is due
     and missing (posts up to 14 days old, so a backlog after downtime still gets its 72h reading);
  2. compute.outcome for every post with a 72h snapshot and no label yet (catches anything step 1's
     follow-up missed);
  3. compute.baseline once a day for every connected account that has posted for us.
"""

from __future__ import annotations

import argparse
import logging
import time
from dataclasses import dataclass
from typing import Any

import psycopg

from ..config import Settings, get_settings
from .labels import LABEL_VERSION

log = logging.getLogger("media.outcomes")

HORIZONS = ("1h", "24h", "72h")
LOOKBACK = "14 days"
FAILED_COOLDOWN = "6 hours"
BASELINE_EVERY = "24 hours"


@dataclass
class SweepResult:
    pull_metrics: int = 0
    compute_outcome: int = 0
    compute_baseline: int = 0


def _account_ok(fake: bool) -> str:
    if fake:
        return "true"
    # Mock-connected accounts (creator portal dev mode) are polled with fake data, token or not.
    return "((sa.access_token_enc is not null and sa.revoked_at is null) or left(sa.platform_account_id, 5) = 'mock_')"


def _not_recently_failed(key_sql: str) -> str:
    return (
        "not exists (select 1 from public.jobs j where j.dedupe_key = " + key_sql + " and j.status in"
        " ('failed', 'dead') and j.updated_at > now() - interval '" + FAILED_COOLDOWN + "')"
    )


def sweep(conn: psycopg.Connection[Any], settings: Settings) -> SweepResult:
    res = SweepResult()
    ok = _account_ok(settings.outcomes_fake_platforms)

    for h in HORIZONS:
        key = f"'pull.metrics:' || p.id || ':{h}'"
        rows = conn.execute(
            f"""
            select public.enqueue_job('pull.metrics', jsonb_build_object('post_id', p.id, 'horizon', %s::text),
                                      p.org_id, now(), {key})
            from public.posts p
            join public.social_accounts sa on sa.id = p.social_account_id
            where p.publish_status = 'published'
              and p.posted_at is not null
              and p.posted_at > now() - interval '{LOOKBACK}'
              and p.posted_at + %s::interval <= now()
              and {ok}
              and not exists (select 1 from public.metric_snapshots s where s.post_id = p.id and s.horizon = %s::public.metric_horizon)
              and {_not_recently_failed(key)}
            """,
            (h, h.replace("h", " hours"), h),
        ).fetchall()
        res.pull_metrics += len(rows)

    key = "'compute.outcome:' || p.id"
    rows = conn.execute(
        f"""
        select public.enqueue_job('compute.outcome', jsonb_build_object('post_id', p.id), p.org_id, now(), {key})
        from public.posts p
        join public.metric_snapshots s on s.post_id = p.id and s.horizon = '72h' and s.views is not null
        where not exists (select 1 from public.post_outcomes o where o.post_id = p.id and o.label_version = %s)
          and {_not_recently_failed(key)}
        """,
        (LABEL_VERSION,),
    ).fetchall()
    res.compute_outcome = len(rows)

    key = "'compute.baseline:' || sa.id"
    rows = conn.execute(
        f"""
        select public.enqueue_job('compute.baseline', jsonb_build_object('social_account_id', sa.id), sa.org_id,
                                  now(), {key})
        from public.social_accounts sa
        where {ok}
          and exists (select 1 from public.posts p where p.social_account_id = sa.id and p.publish_status = 'published'
                      and p.posted_at > now() - interval '{LOOKBACK}')
          and not exists (select 1 from public.creator_baselines b where b.social_account_id = sa.id
                          and b.details ->> 'purpose' = 'daily' and b.computed_at > now() - interval '{BASELINE_EVERY}')
          and {_not_recently_failed(key)}
        """
    ).fetchall()
    res.compute_baseline = len(rows)
    conn.commit()
    return res


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="media-outcomes")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("sweep", help="enqueue due metric pulls, labels and baselines")
    sp.add_argument("--loop", type=float, metavar="SECONDS", help="repeat every SECONDS instead of exiting")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    settings = get_settings()
    while True:
        with psycopg.connect(settings.database_url) as conn:
            log.info("sweep: %s", sweep(conn, settings))
        if not args.loop:
            return
        time.sleep(args.loop)


if __name__ == "__main__":
    main()
