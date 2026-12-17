# ruff: noqa: E501 - long SQL seed statements
"""Experiment framework against the real schema: arm locking, experiment rows, the weekly sweep, the report job,
and the stored report reproducing the hand-calculated check from test_experiment_stats.

Needs a migrated database (pnpm db:test-reset) and MEDIA_DB_TESTS=1.
"""

import json
import math
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest

from media.config import Settings, get_settings
from media.experiments import jobs
from media.experiments.report import run_report
from media.worker import drain

from .test_experiment_stats import HAND


@pytest.fixture
def conn(db_url: str) -> Iterator[psycopg.Connection]:
    get_settings.cache_clear()
    with psycopg.connect(db_url) as c:
        # Each test starts from no experiments, so the pooled pilot row is created fresh.
        c.execute("delete from public.experiments")
        c.commit()
        yield c


@pytest.fixture
def settings(db_url: str) -> Settings:
    get_settings.cache_clear()
    return get_settings()


def one(conn: psycopg.Connection, sql: str, *args: Any) -> Any:
    row = conn.execute(sql, args).fetchone()
    assert row is not None
    return row[0]


class World:
    """One brand org with a campaign, and creators with connected accounts."""

    def __init__(self, conn: psycopg.Connection) -> None:
        self.conn = conn
        user = one(
            conn,
            "insert into auth.users (email, raw_user_meta_data) values (%s, %s) returning id",
            f"{uuid.uuid4()}@b.test",
            json.dumps({"role": "brand"}),
        )
        self.org = one(conn, "select org_id from memberships where user_id = %s", user)
        brand = one(conn, "insert into brands (org_id, name) values (%s, 'Acme') returning id", self.org)
        self.camp = one(
            conn,
            "insert into campaigns (org_id, brand_id, name, status) values (%s, %s, %s, 'active') returning id",
            self.org,
            brand,
            f"Launch {uuid.uuid4().hex[:6]}",
        )
        sv = one(
            conn,
            "insert into source_videos (org_id, campaign_id, r2_key, status) values (%s, %s, %s, 'ready') returning id",
            self.org,
            self.camp,
            f"orgs/{self.org}/source/{uuid.uuid4()}/a.mp4",
        )
        self.moment = one(
            conn,
            "insert into moments (org_id, source_video_id, start_s, end_s) values (%s, %s, 1, 8) returning id",
            self.org,
            sv,
        )
        self.creators: dict[str, tuple[Any, Any]] = {}

    def creator(self, name: str, history: list[int] | None = None) -> tuple[Any, Any]:
        if name in self.creators:
            return self.creators[name]
        u = one(
            self.conn, "insert into auth.users (email) values (%s) returning id", f"{uuid.uuid4()}@c.test"
        )
        cid, corg = self.conn.execute("select id, org_id from creators where user_id = %s", (u,)).fetchone()  # type: ignore[misc]
        acct = one(
            self.conn,
            "insert into social_accounts (org_id, creator_id, platform, platform_account_id) values (%s, %s, 'tiktok', %s) returning id",
            corg,
            cid,
            f"acct-{uuid.uuid4().hex[:8]}",
        )
        if history:
            window = [
                {
                    "id": str(i),
                    "published_at": "2026-11-01T00:00:00+00:00",
                    "views": v,
                    "shares": 1,
                    "source": "platform_lifetime",
                }
                for i, v in enumerate(history)
            ]
            self.conn.execute(
                "insert into creator_baselines (org_id, social_account_id, computed_at, median_views_72h, details)"
                " values (%s, %s, '2026-12-01', 1000, %s)",
                (corg, acct, json.dumps({"purpose": "daily", "window": window})),
            )
        self.creators[name] = (cid, acct)
        return cid, acct

    def variant(
        self,
        arm: str | None,
        hook: str = "POV: you forgot again",
        predicted: float = 0.3,
        band: str | None = "medium",
    ) -> tuple[Any, Any, Any]:
        h = one(
            self.conn,
            "insert into hooks (org_id, moment_id, text, hook_type) values (%s, %s, %s, 'pov') returning id",
            self.org,
            self.moment,
            hook,
        )
        v = one(
            self.conn,
            "insert into variants (org_id, campaign_id, moment_id, hook_id, format, length_s, status, selection_arm)"
            " values (%s, %s, %s, %s, 'green_screen', 20, 'selected', %s) returning id",
            self.org,
            self.camp,
            self.moment,
            h,
            arm,
        )
        pred = one(
            self.conn,
            "insert into predictions (org_id, variant_id, model_version, predicted_lift, uncertainty, band)"
            " values (%s, %s, 'stageA-test', %s, 0.2, %s) returning id",
            self.org,
            v,
            predicted,
            band,
        )
        # No experiment_arm given: the trigger copies it from the variant.
        brief = one(
            self.conn,
            "insert into briefs (org_id, campaign_id, variant_id, prediction_id, status, content, predicted_band)"
            " values (%s, %s, %s, %s, 'open', %s, %s) returning id",
            self.org,
            self.camp,
            v,
            pred,
            json.dumps({"hook_line": hook}),
            band,
        )
        return v, brief, pred

    def post(self, creator: str, arm: str, hit: int, posted_at: datetime, lift: float | None = None) -> Any:
        cid, acct = self.creator(creator)
        _, brief, _ = self.variant(arm)
        asg = one(
            self.conn,
            "insert into assignments (org_id, campaign_id, brief_id, creator_id, social_account_id, status, offered_at)"
            " values (%s, %s, %s, %s, %s, 'posted', %s) returning id",
            self.org,
            self.camp,
            brief,
            cid,
            acct,
            posted_at - timedelta(days=1),
        )
        post = one(
            self.conn,
            "insert into posts (org_id, assignment_id, creator_id, social_account_id, platform, url, platform_post_id, posted_at, publish_status)"
            " values (%s, %s, %s, %s, 'tiktok', %s, %s, %s, 'published') returning id",
            self.org,
            asg,
            cid,
            acct,
            f"https://example.test/{uuid.uuid4().hex[:8]}",
            uuid.uuid4().hex,
            posted_at,
        )
        lift = lift if lift is not None else (1.0 if hit else -0.3)
        self.conn.execute(
            "insert into post_outcomes (org_id, post_id, horizon, views, lift_views, is_hit, computed_at)"
            " values (%s, %s, '72h', 1000, %s, %s, %s)",
            (self.org, post, lift, bool(hit), posted_at + timedelta(hours=73)),
        )
        return post


def test_arm_is_inherited_and_locked(conn: psycopg.Connection):
    w = World(conn)
    v, brief, _ = w.variant("random")
    assert one(conn, "select experiment_arm::text from briefs where id = %s", brief) == "random"
    cid, acct = w.creator("A")
    asg = one(
        conn,
        "insert into assignments (org_id, campaign_id, brief_id, creator_id, status) values (%s, %s, %s, %s, 'offered') returning id",
        w.org,
        w.camp,
        brief,
        cid,
    )
    assert one(conn, "select experiment_arm::text from assignments where id = %s", asg) == "random"
    conn.commit()

    for sql, arg in (
        ("update variants set selection_arm = 'model' where id = %s", v),
        ("update briefs set experiment_arm = 'model' where id = %s", brief),
        ("update assignments set experiment_arm = null where id = %s", asg),
    ):
        with pytest.raises(psycopg.errors.CheckViolation, match="locked once set"):
            conn.execute(sql, (arg,))
        conn.rollback()

    # A brief whose arm contradicts its variant is refused.
    v2, _, _ = w.variant("model")
    with pytest.raises(psycopg.errors.CheckViolation, match="does not match"):
        conn.execute(
            "insert into briefs (org_id, campaign_id, variant_id, content, experiment_arm) values (%s, %s, %s, '{}', 'random')",
            (w.org, w.camp, v2),
        )
    conn.rollback()

    # Setting an arm that was null is allowed once (the selector picks after scoring).
    w = World(conn)
    v3, _, _ = w.variant(None)
    conn.execute("update variants set selection_arm = 'explore' where id = %s", (v3,))
    conn.commit()


def test_sweep_creates_experiments_and_runs_report_job(conn: psycopg.Connection, settings: Settings):
    w = World(conn)
    start = datetime(2027, 1, 4, tzinfo=UTC)
    for i, (creator, is_model, y) in enumerate(HAND):
        w.creator(creator, history=[1000, 1100, 900, 5000, 1000, 950])
        w.post(creator, "model" if is_model else "random", y, start + timedelta(hours=6 * i))
    conn.commit()

    now = datetime(2027, 1, 13, 9, tzinfo=UTC)
    res = jobs.sweep(conn, now)
    # The pooled pilot plus one per campaign with random slots (earlier tests' campaigns count too).
    assert res.experiments_created >= 2
    assert one(conn, "select count(*) from experiments where org_id is null and campaign_id is null") == 1
    camp_exp = one(conn, "select id from experiments where campaign_id = %s", w.camp)
    assert res.reports_enqueued >= 2
    # Idempotent.
    assert jobs.sweep(conn, now).experiments_created == 0
    assert jobs.sweep(conn, now).reports_enqueued == 0

    # Make the campaign experiment's start cover the seeded posts (variants were created "now" in wall time).
    conn.execute(
        "update experiments set started_at = %s where id = %s", (start - timedelta(days=1), camp_exp)
    )
    conn.commit()
    drain(conn, settings, "pytest", ["report.experiment"])

    metrics, md = conn.execute(
        "select metrics, markdown from experiment_reports where experiment_id = %s", (camp_exp,)
    ).fetchone()  # type: ignore[misc]
    assert metrics["period_end"].startswith("2027-01-11")
    hr = metrics["comparisons"]["hit_rate"]
    # Same numbers as the hand calculation in test_experiment_stats.
    assert hr["model"]["mean"] == 0.75 and hr["random"]["mean"] == 0.25
    assert hr["se"] == pytest.approx(math.sqrt(0.041015625))
    assert metrics["counts"]["creators_in_both_arms"] == 3
    assert metrics["counts"]["with_covariate"] == 8
    assert metrics["funnel"]["model"]["posts_labeled"] == 4
    assert metrics["calibration"]["by"] == "band"
    assert "Model vs random" in md

    # Stored reports are append-only.
    with pytest.raises(psycopg.errors.RaiseException):
        conn.execute("delete from experiment_reports where experiment_id = %s", (camp_exp,))
    conn.rollback()


def test_report_is_reproducible_at_a_past_period_end(conn: psycopg.Connection):
    w = World(conn)
    t0 = datetime(2027, 2, 1, tzinfo=UTC)
    w.post("A", "model", 1, t0)
    w.post("A", "random", 0, t0 + timedelta(days=1))
    w.post("B", "model", 0, t0 + timedelta(days=10))
    exp = one(
        conn,
        "insert into experiments (org_id, campaign_id, name, status, started_at) values (%s, %s, 'x', 'running', %s) returning id",
        w.org,
        w.camp,
        t0 - timedelta(days=1),
    )
    conn.commit()
    early, _ = run_report(conn, exp, t0 + timedelta(days=5), store=False)
    late, _ = run_report(conn, exp, t0 + timedelta(days=20), store=False)
    assert early["counts"]["model"] == 1 and early["counts"]["random"] == 1
    assert late["counts"]["model"] == 2
    assert early["verdict"]["code"] == "too_early"
