import math
from datetime import UTC, datetime, timedelta

from media.outcomes.labels import (
    HIT_LIFT,
    BaselinePost,
    label,
    select_window,
    share_rate,
    summarize,
)

NOW = datetime(2026, 12, 17, tzinfo=UTC)


def post(
    i: int, views: int | None, *, days: float = 0, source: str = "platform_lifetime", **kw
) -> BaselinePost:  # type: ignore[no-untyped-def]
    return BaselinePost(
        f"p{i}",
        NOW - timedelta(days=4 + i + days),
        views,
        kw.get("shares"),
        source,
        kw.get("short", True),
        kw.get("inst"),
    )


def test_window_takes_20_newest_settled_short_form_posts() -> None:
    posts = [post(i, 1000 + i) for i in range(30)]
    posts.append(BaselinePost("fresh", NOW - timedelta(hours=10), 5, None, "platform_lifetime"))  # under 72 h
    posts.append(
        BaselinePost("long", NOW - timedelta(days=3.5), 5, None, "platform_lifetime", is_short_form=False)
    )
    posts.append(BaselinePost("noviews", NOW - timedelta(days=3.5), None, None, "platform_lifetime"))
    w = select_window(posts, as_of=NOW)
    assert [p.platform_post_id for p in w] == [f"p{i}" for i in range(20)]


def test_window_excludes_the_labeled_post_and_later_posts() -> None:
    posts = [post(i, 100) for i in range(10)]
    w = select_window(posts, as_of=NOW, before=posts[3].published_at, exclude=["p5"])
    assert [p.platform_post_id for p in w] == ["p4", "p6", "p7", "p8", "p9"]


def test_tracked_snapshot_wins_over_platform_count_for_the_same_post() -> None:
    t = NOW - timedelta(days=5)
    posts = [
        BaselinePost("x", t, 9999, None, "platform_lifetime"),
        BaselinePost("x", t, 1234, None, "tracked_72h"),
    ]
    assert [p.views for p in select_window(posts, as_of=NOW)] == [1234]


def test_lift_and_hit_against_median() -> None:
    b = summarize([post(i, v) for i, v in enumerate([100, 200, 300, 400, 500])])
    assert b.median_views == 300
    just_under = label(600, None, None, b)
    assert just_under.lift_views is not None
    assert math.isclose(just_under.lift_views, math.log(601 / 301))
    assert just_under.is_hit is False  # needs more than double
    assert label(700, None, None, b).is_hit is True
    assert label(50, None, None, b).is_hit is False
    assert math.log(2) == HIT_LIFT


def test_too_few_baseline_posts_gives_no_label() -> None:
    b = summarize([post(i, 100) for i in range(4)])
    out = label(10_000, 10, 1, b)
    assert out.lift_views is None and out.is_hit is None and out.lift_shares is None


def test_share_and_install_lifts_use_rates_and_handle_zeros() -> None:
    posts = [post(i, 1000, shares=10, inst=1.0) for i in range(5)]
    b = summarize(posts)
    assert b.median_share_rate == share_rate(10, 1000)
    out = label(1000, 0, 0, b)
    assert out.lift_shares is not None and out.lift_shares < 0
    assert out.lift_installs is not None and math.isfinite(out.lift_installs)
    assert label(1000, 10, None, b).lift_shares == 0.0


def test_baseline_post_json_round_trip() -> None:
    p = post(1, 42, shares=3, source="tracked_72h", inst=0.5)
    assert BaselinePost.from_json(p.to_json()) == p
