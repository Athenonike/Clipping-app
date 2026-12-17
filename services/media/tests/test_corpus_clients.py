"""YouTube/Instagram clients, traits and baseline labels without a database."""

from datetime import UTC, datetime, timedelta

import httpx
import pytest

from media.corpus.config import CorpusSettings
from media.corpus.fake import FakeWorld
from media.corpus.instagram import InstagramClient
from media.corpus.quota import QuotaExhausted
from media.corpus.store import baseline_labels, classify
from media.corpus.traits import hook_text, traits_from_text
from media.corpus.youtube import YouTubeClient, YTVideo, parse_duration


class StubLedger:
    def __init__(self, cap: int = 10_000) -> None:
        self.cap, self.spent, self.ops = cap, 0, []
        self.ig_hashtags_per_week = 30

    def spend(self, platform: str, op: str, key: str | None = None) -> None:
        units = {"search": 100}.get(op, 1) if platform == "youtube" else 1
        if self.spent + units > self.cap:
            raise QuotaExhausted("cap")
        self.spent += units
        self.ops.append((platform, op, key))


def test_parse_duration_and_shorts() -> None:
    assert (
        parse_duration("PT59S") == 59 and parse_duration("PT1M30S") == 90 and parse_duration("PT3M1S") == 181
    )
    assert parse_duration(None) is None
    v = YTVideo("a", "c", None, None, None, None, 58, 1, 1, 1, embed_w=405, embed_h=720)
    assert v.is_short(180)
    v.embed_w, v.embed_h = 1280, 720
    assert not v.is_short(180)  # landscape
    v.embed_w = v.embed_h = None
    v.duration_s = 200
    assert not v.is_short(180)


def test_youtube_key_is_sent_in_a_header_and_quota_is_charged_first() -> None:
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, json={"items": [{"id": {"videoId": "x1"}}]})

    led = StubLedger(cap=150)
    yt = YouTubeClient("secret-key", led, httpx.Client(transport=httpx.MockTransport(handler)))  # type: ignore[arg-type]
    now = datetime.now(UTC)
    ids, _ = yt.search("ai tools", now - timedelta(days=90), now - timedelta(days=7))
    assert ids == ["x1"]
    assert "secret-key" not in str(seen[0].url) and seen[0].headers["x-goog-api-key"] == "secret-key"
    with pytest.raises(QuotaExhausted):
        yt.search("again", now - timedelta(days=90), now)  # 200 > 150: refused before any request
    assert len(seen) == 1 and led.spent == 100


def test_fake_world_round_trip() -> None:
    w = FakeWorld()
    led = StubLedger()
    yt = YouTubeClient("k", led, w.client())  # type: ignore[arg-type]
    vids = yt.videos(["UCfake001_3", "UCfake001_4", "deleted_video"])
    assert [v.id for v in vids] == ["UCfake001_3", "UCfake001_4"] and all(v.is_short(180) for v in vids)
    ch = yt.channels(["UCfake001"])[0]
    assert ch.uploads_playlist == "UUfake001" and len(yt.recent_uploads(ch.uploads_playlist)) == 40
    ig = InstagramClient("me", "tok", led, http=w.client())  # type: ignore[arg-type]
    acct = ig.business_discovery("somecoach")
    assert acct.followers and len(acct.media) == 30 and acct.media[0].is_video and acct.media[0].views
    top = ig.hashtag_top_media("fitnesstips")
    assert len(top) == 20 and top[0].timestamp is not None


def test_hook_text_and_traits() -> None:
    assert hook_text("POV: you finally fixed it #shorts #ai", "ignored") == "POV: you finally fixed it"
    assert (
        hook_text(None, "Tired of wasting hours? Try this\n#apps https://x.y")
        == "Tired of wasting hours? Try this"
    )
    t = traits_from_text("Tired of wasting 3 hours? You need this", "Link in bio #a #b #c #d #e", 14)
    assert t["hook_named_pain"] and t["hook_question"] and t["hook_second_person"] and t["hook_number"]
    assert t["duration_bucket"] == "le15" and t["cta"] == "link" and t["hashtags"] == "many"
    assert t["hook_words"] == "medium"
    assert "hook_question" not in traits_from_text(None)


def test_baseline_labels_leave_one_out_and_age_window() -> None:
    s = CorpusSettings()
    now = datetime(2026, 12, 17, tzinfo=UTC)
    posts = [(f"p{i}", 1000.0, now - timedelta(days=10 + i)) for i in range(8)]
    posts.append(("hit", 5000.0, now - timedelta(days=9)))
    posts.append(("meh", 1600.0, now - timedelta(days=30)))
    posts.append(("young", 90000.0, now - timedelta(days=2)))  # still gaining views
    posts.append(("old", 90000.0, now - timedelta(days=400)))
    lab = baseline_labels(posts, s, now)
    assert lab["hit"].is_viral is True and lab["hit"].median == 1000.0
    assert lab["meh"].is_viral is None  # between 1.25x and 2x
    assert lab["p0"].is_viral is False
    assert lab["young"].ratio is None and lab["old"].ratio is None
    few = baseline_labels(posts[:4], s, now)
    assert all(x.is_viral is None for x in few.values())  # fewer than 5 other posts
    assert classify(2.0, s) is True and classify(1.25, s) is False and classify(1.5, s) is None
