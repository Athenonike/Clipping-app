# ruff: noqa: E501 - SQL text
"""Scheduling for the model-vs-random experiment (virality brief V5).

    media-experiments sweep                 ensure experiment rows exist, enqueue any due weekly report
    media-experiments sweep --loop 3600     the same, every hour (run as its own process or from cron)
    media-experiments report EXPERIMENT_ID [--period-end ISO] [--no-store]
                                            build one report now and print the markdown

sweep is idempotent: experiments have partial unique indexes, and report jobs have a dedupe key per
(experiment, week).
"""

from __future__ import annotations

import argparse
import logging
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
from clipping_contracts.models import ReportExperimentPayload
from psycopg.types.json import Jsonb

from ..config import get_settings
from ..handlers import JobContext, PermanentError, handler
from .report import run_report

log = logging.getLogger("media.experiments")

POOLED_NAME = "pilot: model vs random"
POOLED_DESIGN = {
    "random_share": 0.5,
    "explore_share": 0.2,
    "primary_metric": "hit_rate",
    "cuped": True,
    "scope": "all campaigns",
}


@handler("report.experiment")
def report_experiment(payload: ReportExperimentPayload, ctx: JobContext) -> None:
    try:
        report, _ = run_report(ctx.conn, payload.experiment_id, payload.period_end)
    except LookupError as e:
        raise PermanentError(str(e)) from e
    ctx.conn.commit()
    log.info("report %s %s: %s", payload.experiment_id, payload.period_end, report["verdict"]["code"])


def week_end(now: datetime) -> datetime:
    """The most recent Monday 00:00 UTC at or before now: each weekly report covers posts up to then."""
    d = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    return d - timedelta(days=d.weekday())


@dataclass
class SweepResult:
    experiments_created: int = 0
    reports_enqueued: int = 0


def ensure_experiments(conn: psycopg.Connection[Any]) -> int:
    """One pooled pilot experiment, plus one per campaign that has issued a random-arm slot."""
    created = 0
    row = conn.execute(
        """
        insert into public.experiments (org_id, campaign_id, name, design, status, started_at)
        select null, null, %s, %s, 'running', min(v.created_at)
        from public.variants v where v.selection_arm is not null
        having count(*) > 0
        on conflict (name) where campaign_id is null and org_id is null do nothing
        returning id
        """,
        (POOLED_NAME, Jsonb(POOLED_DESIGN)),
    ).fetchall()
    created += len(row)
    rows = conn.execute(
        """
        insert into public.experiments (org_id, campaign_id, name, design, status, started_at)
        select v.org_id, v.campaign_id, 'campaign ' || c.name,
               coalesce((select gb.params -> 'selection' from public.generation_batches gb
                         where gb.campaign_id = v.campaign_id and gb.params ? 'selection'
                         order by gb.created_at limit 1), '{}'::jsonb),
               'running', min(v.created_at)
        from public.variants v
        join public.campaigns c on c.id = v.campaign_id
        where v.campaign_id in (select campaign_id from public.variants where selection_arm = 'random')
          and v.selection_arm is not null
        group by v.org_id, v.campaign_id, c.name
        on conflict (campaign_id) where campaign_id is not null do nothing
        returning id
        """
    ).fetchall()
    created += len(rows)
    return created


def sweep(conn: psycopg.Connection[Any], now: datetime | None = None) -> SweepResult:
    res = SweepResult(experiments_created=ensure_experiments(conn))
    end = week_end(now or datetime.now(UTC))
    rows = conn.execute(
        """
        select public.enqueue_job('report.experiment',
                                  jsonb_build_object('experiment_id', e.id, 'period_end', %(end)s::timestamptz),
                                  e.org_id, now(), 'report.experiment:' || e.id || ':' || %(key)s)
        from public.experiments e
        where e.status = 'running'
          and (e.started_at is null or e.started_at < %(end)s)
          and not exists (select 1 from public.experiment_reports r where r.experiment_id = e.id and r.period_end = %(end)s)
          and not exists (select 1 from public.jobs j where j.dedupe_key = 'report.experiment:' || e.id || ':' || %(key)s
                          and (j.status in ('queued', 'running')
                               or (j.status in ('failed', 'dead') and j.updated_at > now() - interval '6 hours')))
        """,
        {"end": end, "key": end.date().isoformat()},
    ).fetchall()
    res.reports_enqueued = len(rows)
    conn.commit()
    return res


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="media-experiments")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("sweep", help="ensure experiment rows and enqueue due weekly reports")
    sp.add_argument("--loop", type=float, metavar="SECONDS", help="repeat every SECONDS instead of exiting")
    rp = sub.add_parser("report", help="build one report now and print it")
    rp.add_argument("experiment_id", type=UUID)
    rp.add_argument("--period-end", type=datetime.fromisoformat, help="ISO time; default now")
    rp.add_argument("--no-store", action="store_true", help="print only; do not save to experiment_reports")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    settings = get_settings()
    if args.cmd == "report":
        end = args.period_end or datetime.now(UTC)
        if end.tzinfo is None:
            end = end.replace(tzinfo=UTC)
        with psycopg.connect(settings.database_url) as conn:
            _, md = run_report(conn, args.experiment_id, end, store=not args.no_store)
            conn.commit()
        print(md)
        return
    while True:
        with psycopg.connect(settings.database_url) as conn:
            log.info("sweep: %s", sweep(conn))
        if not args.loop:
            return
        time.sleep(args.loop)


if __name__ == "__main__":
    main()
