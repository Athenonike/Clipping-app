# ruff: noqa: E501, S608 - SQL text; only fixed scope clauses are interpolated, values are bound parameters.
"""The weekly model-vs-random report (virality brief V5).

load_posts() reads labeled posts from the post_outcome_labels view (brief V3), build_report() turns them into
numbers (pure, so a hand calculation can be checked against it), render_markdown() makes them readable, and
run_report() does all three for one experiment and stores the result in experiment_reports.

Reports are cumulative from the experiment's start to period_end, and reproducible: only posts published and
labels computed before period_end count.
"""

from __future__ import annotations

import math
import statistics
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from ..outcomes.labels import HIT_LIFT, LABEL_VERSION, MIN_BASELINE_POSTS
from . import stats

REPORT_VERSION = "v5.1"
WINSOR_Q = 0.99
MISSES = 10
# Design assumptions from the virality model doc, used for the progress line.
DESIGN_RANDOM_HIT_RATE = 0.15
DESIGN_MODEL_HIT_RATE = 0.22
STOP_POSTS_PER_ARM = 600
MIN_POSTS_FOR_VERDICT = 100
FEW_CLUSTERS = 20


@dataclass(frozen=True)
class PostRow:
    post_id: str
    creator_id: str
    social_account_id: str | None
    campaign_id: str
    arm: str
    platform: str
    posted_at: datetime
    is_hit: bool
    lift_views: float
    lift_shares: float | None = None
    lift_installs: float | None = None
    predicted_lift: float | None = None
    predicted_by: str | None = None
    band: str | None = None
    brief_id: str | None = None
    hook_text: str | None = None
    hook_type: str | None = None
    format: str | None = None
    url: str | None = None


@dataclass(frozen=True)
class Covariate:
    """Pre-period behaviour of one creator account, from its earliest baseline window."""

    hit_rate: float
    mean_lift: float


@dataclass
class Experiment:
    id: UUID
    org_id: UUID | None
    campaign_id: UUID | None
    name: str
    design: dict[str, Any]
    started_at: datetime | None
    status: str = "running"
    funnel: dict[str, dict[str, int]] = field(default_factory=dict)


# ---------------------------------------------------------------- loading


def load_experiment(conn: psycopg.Connection[Any], experiment_id: UUID) -> Experiment | None:
    with conn.cursor(row_factory=dict_row) as cur:
        r = cur.execute(
            "select id, org_id, campaign_id, name, design, started_at, status::text as status from public.experiments where id = %s",
            (experiment_id,),
        ).fetchone()
    return None if r is None else Experiment(**r)


def _scope(exp: Experiment, alias: str) -> tuple[str, dict[str, Any]]:
    return (
        f"(%(campaign)s::uuid is null or {alias}.campaign_id = %(campaign)s) and (%(org)s::uuid is null or {alias}.org_id = %(org)s)",
        {"campaign": exp.campaign_id, "org": exp.org_id},
    )


def load_posts(conn: psycopg.Connection[Any], exp: Experiment, period_end: datetime) -> list[PostRow]:
    where, params = _scope(exp, "l")
    with conn.cursor(row_factory=dict_row) as cur:
        rows = cur.execute(
            f"""
            select l.post_id::text, l.creator_id::text, l.social_account_id::text, l.campaign_id::text,
                   l.experiment_arm::text as arm, l.platform::text, l.posted_at, l.is_hit, l.lift_views,
                   l.lift_shares, l.lift_installs, l.predicted_lift, l.predicted_by,
                   b.predicted_band::text as band, l.brief_id::text,
                   coalesce(b.content ->> 'hook_line', h.text) as hook_text, h.hook_type::text, l.format::text, p.url
            from public.post_outcome_labels l
            join public.briefs b on b.id = l.brief_id
            join public.hooks h on h.id = l.hook_id
            join public.posts p on p.id = l.post_id
            where l.horizon = '72h' and l.label_version = %(lv)s
              and l.experiment_arm is not null and l.lift_views is not null and l.is_hit is not null
              and l.posted_at <= %(end)s and l.computed_at <= %(end)s
              and (%(start)s::timestamptz is null or l.posted_at >= %(start)s)
              and {where}
            order by l.posted_at, l.post_id
            """,
            {**params, "lv": LABEL_VERSION, "end": period_end, "start": exp.started_at},
        ).fetchall()
    return [PostRow(**r) for r in rows]


def load_covariates(conn: psycopg.Connection[Any], account_ids: set[str]) -> dict[str, Covariate]:
    """Per account: hit rate and mean lift of the posts in its earliest stored baseline window, i.e. how the
    creator performed against their own median before (or as close as we have to before) the experiment.
    Measured before treatment, so it is a valid CUPED covariate."""
    if not account_ids:
        return {}
    rows = conn.execute(
        """
        select distinct on (social_account_id) social_account_id::text, details -> 'window'
        from public.creator_baselines
        where social_account_id = any(%s::uuid[]) and jsonb_array_length(coalesce(details -> 'window', '[]')) >= %s
        order by social_account_id, computed_at
        """,
        (list(account_ids), MIN_BASELINE_POSTS),
    ).fetchall()
    out: dict[str, Covariate] = {}
    for acct, window in rows:
        views = [w["views"] for w in window if w.get("views") is not None]
        cov = covariate_from_views(views)
        if cov is not None:
            out[acct] = cov
    return out


def covariate_from_views(views: list[int]) -> Covariate | None:
    if len(views) < MIN_BASELINE_POSTS:
        return None
    med = statistics.median(views)
    lifts = [math.log(v + 1) - math.log(med + 1) for v in views]
    return Covariate(
        hit_rate=sum(lift > HIT_LIFT for lift in lifts) / len(lifts), mean_lift=stats.mean(lifts)
    )


def load_funnel(
    conn: psycopg.Connection[Any], exp: Experiment, period_end: datetime
) -> dict[str, dict[str, int]]:
    """Briefs issued, assignments taken, posts published and posts labeled, per arm. If one arm is claimed or
    posted less often, creators are selecting on it and the comparison needs care."""
    where, params = _scope(exp, "b")
    rows = conn.execute(
        f"""
        select b.experiment_arm::text,
               count(distinct b.id) filter (where b.status in ('open', 'closed')),
               count(distinct a.id),
               count(distinct p.id) filter (where p.publish_status = 'published' and p.posted_at <= %(end)s),
               count(distinct o.post_id)
        from public.briefs b
        left join public.assignments a on a.brief_id = b.id and a.offered_at <= %(end)s
        left join public.posts p on p.assignment_id = a.id
        left join public.post_outcomes o on o.post_id = p.id and o.label_version = %(lv)s and o.horizon = '72h'
                                        and o.computed_at <= %(end)s and o.is_hit is not null
        where b.experiment_arm is not null and b.created_at <= %(end)s
          and {where}
        group by 1
        """,
        {**params, "end": period_end, "lv": LABEL_VERSION},
    ).fetchall()
    return {
        r[0]: {"briefs_issued": r[1], "assignments": r[2], "posts_published": r[3], "posts_labeled": r[4]}
        for r in rows
    }


# ---------------------------------------------------------------- numbers


def build_report(
    posts: list[PostRow],
    covariates: dict[str, Covariate],
    *,
    period_end: datetime,
    experiment: Experiment | None = None,
    funnel: dict[str, dict[str, int]] | None = None,
) -> dict[str, Any]:
    test = [p for p in posts if p.arm in ("model", "random")]
    explore = [p for p in posts if p.arm == "explore"]
    is_model = [p.arm == "model" for p in test]
    clusters = [p.creator_id for p in test]
    cov = [covariates.get(p.social_account_id or "") for p in test]

    comparisons: dict[str, Any] = {}

    def add(name: str, ys: list[float], m: list[bool], g: list[str], x: list[float | None] | None) -> None:
        c = stats.compare(name, ys, m, g, x)
        comparisons[name] = c.to_json() if c else None

    hits = [1.0 if p.is_hit else 0.0 for p in test]
    add("hit_rate", hits, is_model, clusters, None)
    add("hit_rate_cuped", hits, is_model, clusters, [c.hit_rate if c else None for c in cov])

    cap = stats.quantile([p.lift_views for p in test], WINSOR_Q) if test else None
    if cap is not None:
        w = stats.winsorize_upper([p.lift_views for p in test], cap)
        add("lift_winsorized", w, is_model, clusters, None)
        add("lift_winsorized_cuped", w, is_model, clusters, [c.mean_lift if c else None for c in cov])

    for name, attr in (("lift_shares", "lift_shares"), ("lift_installs", "lift_installs")):
        sub = [p for p in test if getattr(p, attr) is not None]
        add(
            name,
            [getattr(p, attr) for p in sub],
            [p.arm == "model" for p in sub],
            [p.creator_id for p in sub],
            None,
        )

    n_model = sum(is_model)
    n_random = len(test) - n_model
    creators_both = _creators_in_both_arms(test)
    primary = comparisons.get("hit_rate_cuped") or comparisons.get("hit_rate")
    needed = stats.two_proportion_n(DESIGN_RANDOM_HIT_RATE, DESIGN_MODEL_HIT_RATE)

    out: dict[str, Any] = stats.clean_json(
        {
            "report_version": REPORT_VERSION,
            "label_version": LABEL_VERSION,
            "period_end": period_end.isoformat(),
            "experiment": None
            if experiment is None
            else {
                "id": str(experiment.id),
                "name": experiment.name,
                "campaign_id": str(experiment.campaign_id) if experiment.campaign_id else None,
                "org_id": str(experiment.org_id) if experiment.org_id else None,
                "started_at": experiment.started_at.isoformat() if experiment.started_at else None,
                "design": experiment.design,
            },
            "counts": {
                "posts": len(posts),
                "model": n_model,
                "random": n_random,
                "explore": len(explore),
                "creators": len({p.creator_id for p in test}),
                "creators_in_both_arms": creators_both,
                "campaigns": len({p.campaign_id for p in test}),
                "with_covariate": sum(c is not None for c in cov),
                "scorer_versions": dict(Counter(p.predicted_by or "none" for p in posts)),
            },
            "winsor_cap": cap,
            "comparisons": comparisons,
            "explore": _describe(explore),
            "calibration": calibration(posts),
            "spearman": stats.spearman(
                [p.predicted_lift for p in posts if p.predicted_lift is not None],
                [p.lift_views for p in posts if p.predicted_lift is not None],
            ),
            "weekly": weekly(test),
            "monthly": monthly(test),
            "misses": biggest_misses(posts),
            "funnel": funnel or {},
            "progress": {
                "posts_per_arm_needed_no_cuped": needed,
                # Scaled by the variance CUPED actually removed on this data, not the textbook halving.
                "posts_per_arm_needed_cuped": math.ceil(
                    needed * (1 - _reduction(comparisons.get("hit_rate_cuped")))
                ),
                "stop_at_posts_per_arm": STOP_POSTS_PER_ARM,
            },
            "verdict": verdict(primary, min(n_model, n_random)),
            "warnings": warnings(test, cov, funnel or {}),
        }
    )
    return out


def _reduction(c: dict[str, Any] | None) -> float:
    fit = (c or {}).get("cuped") or {}
    return float(fit.get("variance_reduction") or 0.0)


def _creators_in_both_arms(test: list[PostRow]) -> int:
    arms: dict[str, set[str]] = defaultdict(set)
    for p in test:
        arms[p.creator_id].add(p.arm)
    return sum(len(a) == 2 for a in arms.values())


def _describe(ps: list[PostRow]) -> dict[str, Any]:
    if not ps:
        return {"n": 0}
    return {
        "n": len(ps),
        "hit_rate": sum(p.is_hit for p in ps) / len(ps),
        "mean_lift": stats.mean([p.lift_views for p in ps]),
    }


def calibration(posts: list[PostRow]) -> dict[str, Any]:
    """Actual hit rate per predicted bucket: the brief's band when most posts have one, else tertiles of
    predicted lift. Well calibrated means high > medium > low."""
    scored = [p for p in posts if p.predicted_lift is not None]
    if not scored:
        return {"by": None, "buckets": [], "monotonic": None}
    banded = [p for p in scored if p.band]
    if len(banded) * 2 >= len(scored):
        by = "band"
        groups: dict[str, list[PostRow]] = defaultdict(list)
        for p in banded:
            groups[p.band or ""].append(p)
        order = [b for b in ("low", "medium", "high") if b in groups]
    else:
        by = "predicted_lift_tertile"
        preds = [p.predicted_lift for p in scored if p.predicted_lift is not None]
        t1, t2 = stats.quantile(preds, 1 / 3), stats.quantile(preds, 2 / 3)
        groups = defaultdict(list)
        for p in scored:
            x = p.predicted_lift or 0.0
            groups["low" if x <= t1 else "medium" if x <= t2 else "high"].append(p)
        order = [b for b in ("low", "medium", "high") if b in groups]
    buckets: list[dict[str, Any]] = [
        {
            "bucket": b,
            "n": len(groups[b]),
            "mean_predicted_lift": stats.mean([p.predicted_lift or 0.0 for p in groups[b]]),
            "mean_actual_lift": stats.mean([p.lift_views for p in groups[b]]),
            "hit_rate": sum(p.is_hit for p in groups[b]) / len(groups[b]),
        }
        for b in order
    ]
    rates = [x["hit_rate"] for x in buckets]
    return {
        "by": by,
        "buckets": buckets,
        "monotonic": all(a <= b for a, b in zip(rates, rates[1:], strict=False)) if len(rates) > 1 else None,
    }


def _period_table(test: list[PostRow], key: Any) -> list[dict[str, Any]]:
    groups: dict[str, dict[str, list[bool]]] = defaultdict(lambda: {"model": [], "random": []})
    for p in test:
        groups[key(p)][p.arm].append(p.is_hit)
    out = []
    for k in sorted(groups):
        g = groups[k]
        row: dict[str, Any] = {"period": k}
        for arm in ("model", "random"):
            row[f"{arm}_n"] = len(g[arm])
            row[f"{arm}_hit_rate"] = sum(g[arm]) / len(g[arm]) if g[arm] else None
        out.append(row)
    return out


def weekly(test: list[PostRow]) -> list[dict[str, Any]]:
    return _period_table(test, lambda p: "{}-W{:02d}".format(*p.posted_at.isocalendar()[:2]))


def monthly(test: list[PostRow]) -> list[dict[str, Any]]:
    return _period_table(test, lambda p: p.posted_at.strftime("%Y-%m"))


def biggest_misses(posts: list[PostRow], n: int = MISSES) -> list[dict[str, Any]]:
    scored = [p for p in posts if p.predicted_lift is not None]
    scored.sort(key=lambda p: (-abs((p.predicted_lift or 0.0) - p.lift_views), p.post_id))
    return [
        {
            "post_id": p.post_id,
            "brief_id": p.brief_id,
            "arm": p.arm,
            "platform": p.platform,
            "hook": p.hook_text,
            "hook_type": p.hook_type,
            "format": p.format,
            "predicted_lift": p.predicted_lift,
            "actual_lift": p.lift_views,
            "error": (p.predicted_lift or 0.0) - p.lift_views,
            "url": p.url,
        }
        for p in scored[:n]
    ]


def verdict(primary: dict[str, Any] | None, n_per_arm: int) -> dict[str, str]:
    if primary is None or n_per_arm == 0:
        return {"code": "no_data", "text": "No labeled posts in one of the arms yet."}
    lo, hi = primary.get("ci_low"), primary.get("ci_high")
    if n_per_arm < MIN_POSTS_FOR_VERDICT or lo is None or hi is None:
        return {
            "code": "too_early",
            "text": f"Too early to read: {n_per_arm} posts in the smaller arm (need about {MIN_POSTS_FOR_VERDICT} before the interval means much).",
        }
    if lo > 0:
        return {
            "code": "model_ahead",
            "text": "Model-picked posts hit more often than random ones; the 95% interval excludes zero. The design asks for the gap to hold two months running before claiming it.",
        }
    if hi < 0:
        return {
            "code": "model_behind",
            "text": "Model-picked posts hit LESS often than random ones; the 95% interval excludes zero. Check the misses and the calibration before issuing more model briefs.",
        }
    if n_per_arm >= STOP_POSTS_PER_ARM:
        return {
            "code": "no_gap_stop",
            "text": f"No detectable gap after {n_per_arm} posts per arm. Per the design: keep the rubric and bandit, stop investing in the trained scorer until there is more data.",
        }
    return {
        "code": "inconclusive",
        "text": "Not conclusive yet: the interval still includes zero. Keep running.",
    }


def warnings(
    test: list[PostRow], cov: list[Covariate | None], funnel: dict[str, dict[str, int]]
) -> list[str]:
    out = []
    creators = {p.creator_id for p in test}
    if test and len(creators) < FEW_CLUSTERS:
        out.append(
            f"Only {len(creators)} creators: clustered intervals are optimistic with fewer than {FEW_CLUSTERS}."
        )
    if test and sum(c is not None for c in cov) < len(test) / 2:
        out.append("Fewer than half the posts have a pre-period covariate, so CUPED removes little variance.")
    m, r = funnel.get("model"), funnel.get("random")
    if m and r and m["briefs_issued"] and r["briefs_issued"]:
        tm = m["posts_published"] / m["briefs_issued"]
        tr = r["posts_published"] / r["briefs_issued"]
        if max(tm, tr) > 0 and abs(tm - tr) / max(tm, tr) > 0.2:
            out.append(
                f"Creators post model briefs and random briefs at different rates ({tm:.0%} vs {tr:.0%} of issued briefs): "
                "they may be choosing on brief quality, so part of the gap is selection, not prediction."
            )
    return out


# ---------------------------------------------------------------- markdown


def _pct(x: float | None) -> str:
    return "n/a" if x is None else f"{x:.1%}"


def _num(x: float | None, d: int = 3) -> str:
    return "n/a" if x is None else f"{x:.{d}f}"


def render_markdown(r: dict[str, Any]) -> str:
    exp = r.get("experiment") or {}
    c = r["counts"]
    lines = [
        f"# Model vs random: {exp.get('name', 'experiment')}",
        "",
        f"Cumulative to {r['period_end']}. Posts: {c['model']} model, {c['random']} random, {c['explore']} explore, "
        f"from {c['creators']} creators ({c['creators_in_both_arms']} in both arms) across {c['campaigns']} campaigns.",
        "",
        f"**Verdict:** {r['verdict']['text']}",
        "",
        "## Primary and secondary metrics (model minus random)",
        "",
        "| Metric | Model | Random | Difference | 95% interval | p |",
        "|---|---|---|---|---|---|",
    ]
    labels = {
        "hit_rate": ("Hit rate", True),
        "hit_rate_cuped": ("Hit rate, CUPED", True),
        "lift_winsorized": ("Winsorized lift", False),
        "lift_winsorized_cuped": ("Winsorized lift, CUPED", False),
        "lift_shares": ("Shares per view lift", False),
        "lift_installs": ("Installs per 1k views lift", False),
    }
    for key, (label, is_rate) in labels.items():
        cmp_ = r["comparisons"].get(key)
        if not cmp_:
            lines.append(f"| {label} | n/a | n/a | n/a | n/a | n/a |")
            continue
        f = _pct if is_rate else _num
        lines.append(
            f"| {label} | {f(cmp_['model']['mean'])} (n={cmp_['model']['n']}) | {f(cmp_['random']['mean'])} (n={cmp_['random']['n']}) "
            f"| {f(cmp_['diff'])} | {f(cmp_['ci_low'])} to {f(cmp_['ci_high'])} | {_num(cmp_['p_value'])} |"
        )
    hc = r["comparisons"].get("hit_rate_cuped") or {}
    fit = hc.get("cuped") or {}
    lines += [
        "",
        f"Hit = lift above ln 2 (at least double the creator's median). Lift capped at the pooled 99th percentile "
        f"({_num(r['winsor_cap'])}) for both arms. CUPED covariate: each account's pre-period hit rate and mean lift; "
        f"{c['with_covariate']} of {c['model'] + c['random']} posts have one, theta {_num(fit.get('theta'))}, "
        f"variance removed {_pct(fit.get('variance_reduction'))}. Intervals cluster by creator.",
        "",
        f"Explore slots (not in the comparison): n={r['explore'].get('n', 0)}, hit rate {_pct(r['explore'].get('hit_rate'))}.",
        "",
        "## Progress",
        "",
        f"About {r['progress']['posts_per_arm_needed_no_cuped']} posts per arm detect 15% -> 22% at 80% power without CUPED, "
        f"about {r['progress']['posts_per_arm_needed_cuped']} with CUPED at the variance reduction seen so far. Stop rule: no gap after {r['progress']['stop_at_posts_per_arm']} per arm.",
        "",
        "## Calibration",
        "",
        f"Bucketed by {r['calibration']['by'] or 'n/a'}; Spearman(predicted, actual lift) = {_num(r['spearman'])}; "
        f"monotonic: {r['calibration']['monotonic']}.",
        "",
        "| Bucket | n | Mean predicted lift | Mean actual lift | Hit rate |",
        "|---|---|---|---|---|",
    ]
    for b in r["calibration"]["buckets"]:
        lines.append(
            f"| {b['bucket']} | {b['n']} | {_num(b['mean_predicted_lift'])} | {_num(b['mean_actual_lift'])} | {_pct(b['hit_rate'])} |"
        )
    lines += [
        "",
        "## By week",
        "",
        "| Week | Model n | Model hit rate | Random n | Random hit rate |",
        "|---|---|---|---|---|",
    ]
    for w in r["weekly"]:
        lines.append(
            f"| {w['period']} | {w['model_n']} | {_pct(w['model_hit_rate'])} | {w['random_n']} | {_pct(w['random_hit_rate'])} |"
        )
    lines += [
        "",
        "## Funnel by arm",
        "",
        "| Arm | Briefs issued | Assignments | Posts | Labeled |",
        "|---|---|---|---|---|",
    ]
    for arm in ("model", "random", "explore"):
        f_ = r["funnel"].get(arm)
        if f_:
            lines.append(
                f"| {arm} | {f_['briefs_issued']} | {f_['assignments']} | {f_['posts_published']} | {f_['posts_labeled']} |"
            )
    lines += [
        "",
        f"## {len(r['misses'])} biggest misses",
        "",
        "| Arm | Hook | Type / format | Predicted | Actual | Post |",
        "|---|---|---|---|---|---|",
    ]
    for m in r["misses"]:
        hook = (m["hook"] or "").replace("|", "/").replace("\n", " ")[:90]
        lines.append(
            f"| {m['arm']} | {hook} | {m['hook_type']} / {m['format']} | {_num(m['predicted_lift'], 2)} | {_num(m['actual_lift'], 2)} | {m['url'] or m['post_id']} |"
        )
    if r["warnings"]:
        lines += ["", "## Warnings", ""] + [f"- {w}" for w in r["warnings"]]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- run and store


def run_report(
    conn: psycopg.Connection[Any], experiment_id: UUID, period_end: datetime, *, store: bool = True
) -> tuple[dict[str, Any], str]:
    exp = load_experiment(conn, experiment_id)
    if exp is None:
        raise LookupError(f"experiment {experiment_id} not found")
    posts = load_posts(conn, exp, period_end)
    covs = load_covariates(conn, {p.social_account_id for p in posts if p.social_account_id})
    funnel = load_funnel(conn, exp, period_end)
    report = build_report(posts, covs, period_end=period_end, experiment=exp, funnel=funnel)
    md = render_markdown(report)
    if store:
        conn.execute(
            "insert into public.experiment_reports (org_id, experiment_id, period_end, report_version, metrics, markdown)"
            " values (%s, %s, %s, %s, %s, %s)",
            (exp.org_id, exp.id, period_end, REPORT_VERSION, Jsonb(report), md),
        )
    return report, md
