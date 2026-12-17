"""Find the viral videos worth studying for one upload.

1. profile(): Claude watches the upload (transcript + a few frames) and names its niche, the hashtags and
   search terms that niche uses, and what a reference must look like for its edit to be rebuildable on
   this footage (same format: a talking-head tutorial can't copy a drone montage).
2. load_candidates(): reads posts found for those hashtags (an Apify Instagram scrape export or any JSON
   list with the same fields) into one shape.
3. rank(): scores each post by how far it beat its own account's normal (a breakout), not raw views, so
   the study learns what made a video travel rather than which account is biggest.
4. shortlist(): Claude keeps the ranked posts whose format can be rebuilt from this footage.

The result is a fetch list: the videos to download (the cloud can't reach IG/YT video files; they are
fetched in the creator's own browser) and then `media-evolve copy`.
"""

from __future__ import annotations

import math
import os
import statistics
import subprocess  # noqa: S404 - fixed binaries, argument lists, no shell
import tempfile
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, Field

from .llm import Claude, image_block
from .spec import SourceMap


class NicheProfile(BaseModel):
    niche: str = Field(
        description="The niche in a few words, as a viewer would put it (e.g. men's hair styling)."
    )
    format: str = Field(
        description="The upload's format: who is on screen, what they do, how it is shot (e.g. one guy "
        "talking to camera while styling his hair with a product)."
    )
    audience: str = Field(description="Who watches this niche, in one sentence.")
    hashtags: list[str] = Field(
        description="6-10 Instagram/TikTok hashtags (no #) where the top videos of this niche and format "
        "live, most specific first. Real, widely used tags only."
    )
    search_terms: list[str] = Field(
        description="4-6 plain search phrases a viewer would type to find these videos."
    )
    rebuildable: str = Field(
        description="What a reference video must look like for its edit to be rebuilt from this footage: "
        "the formats that fit and the ones that do not."
    )


class Candidate(BaseModel):
    url: str
    owner: str
    plays: int
    likes: int = 0
    comments: int = 0
    duration: float = 0.0
    caption: str = ""
    posted: str = ""
    video_url: str = ""
    baseline_only: bool = Field(
        default=False, description="Only used to measure its account's normal (e.g. a profile scrape)."
    )
    breakout: float = 0.0
    score: float = 0.0


class _Pick(BaseModel):
    index: int
    why: str = Field(description="One line: what this edit does that is worth copying.")


class _Picks(BaseModel):
    picks: list[_Pick]


PROFILE_SYSTEM = (
    "You classify short-form videos for an editor who will study the most viral videos in the same "
    "niche and rebuild their edits on this footage. Be concrete and use the words creators and viewers "
    "in this niche actually use."
)


def _frames(path: str, duration: float, n: int, tmp: str) -> list[str]:
    out = []
    for i in range(n):
        t = duration * (i + 0.5) / n
        f = os.path.join(tmp, f"f{i}.jpg")
        cmd = [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-ss",
            f"{t:.2f}",
            "-i",
            path,
            "-frames:v",
            "1",
            "-vf",
            "scale=360:-2",
            f,
        ]
        subprocess.run(cmd, check=True)  # noqa: S603
        out.append(f)
    return out


def profile(claude: Claude, src: SourceMap, model: str = "claude-opus-5-5") -> NicheProfile:
    with tempfile.TemporaryDirectory() as tmp:
        content: list[dict[str, Any]] = [image_block(f) for f in _frames(src.path, src.duration, 4, tmp)]
    content.append(
        {
            "type": "text",
            "text": f"Brand: {src.brand or 'unknown'}\nLength: {src.duration:.1f}s\n"
            f"What happens: {src.summary}\nTranscript: {src.transcript()}",
        }
    )
    return claude.parse(
        stage="niche",
        model=model,
        system=PROFILE_SYSTEM,
        content=content,
        schema=NicheProfile,
        effort="low",
        max_tokens=4000,
    )


def _num(x: Any) -> int:
    try:
        return int(x or 0)
    except (TypeError, ValueError):
        return 0


def load_candidates(items: list[dict[str, Any]]) -> list[Candidate]:
    """Accepts Apify instagram-scraper / reel-scraper items; skips photos and posts with no play count."""
    seen: set[str] = set()
    out = []
    for it in items:
        url = str(it.get("url") or it.get("inputUrl") or "")
        plays = _num(it.get("videoPlayCount") or it.get("playsCount") or it.get("videoViewCount"))
        if not url or url in seen or plays <= 0:
            continue
        seen.add(url)
        out.append(
            Candidate(
                url=url,
                owner=str(it.get("ownerUsername") or ""),
                plays=plays,
                likes=_num(it.get("likesCount")),
                comments=_num(it.get("commentsCount")),
                duration=float(it.get("videoDuration") or 0.0),
                caption=str(it.get("caption") or "")[:300],
                posted=str(it.get("timestamp") or ""),
                video_url=str(it.get("videoUrl") or ""),
                baseline_only=bool(it.get("baselineOnly")),
            )
        )
    return out


def _age_days(posted: str, now: datetime) -> float:
    try:
        t = datetime.fromisoformat(posted.replace("Z", "+00:00"))
    except ValueError:
        return 365.0
    return max(0.0, (now - t).total_seconds() / 86400)


def rank(
    cands: list[Candidate],
    min_duration: float = 6.0,
    max_duration: float = 60.0,
    min_age_days: float = 3.0,
    now: datetime | None = None,
) -> list[Candidate]:
    """Breakout = plays / the account's median plays among the posts found (needs 3+ posts from that
    account; otherwise the median of all posts found). Score = log10(plays) * sqrt(breakout), so a
    10x breakout on a mid account beats a 1x post on a giant one, but reach still counts.
    Posts marked baseline_only (an account's recent reels) count toward its normal but are not returned."""
    now = now or datetime.now(UTC)
    pool = [
        c
        for c in cands
        if min_duration <= (c.duration or min_duration) <= max_duration
        and _age_days(c.posted, now) >= min_age_days
    ]
    if not pool:
        return []
    overall = statistics.median(c.plays for c in pool)
    by_owner: dict[str, list[int]] = {}
    for c in pool:
        by_owner.setdefault(c.owner, []).append(c.plays)
    for c in pool:
        base = statistics.median(by_owner[c.owner]) if len(by_owner[c.owner]) >= 3 else overall
        c.breakout = round(c.plays / max(base, 1.0), 2)
        c.score = round(math.log10(max(c.plays, 10)) * math.sqrt(min(c.breakout, 50.0)), 3)
    return sorted((c for c in pool if not c.baseline_only), key=lambda c: c.score, reverse=True)


def shortlist(
    claude: Claude,
    prof: NicheProfile,
    ranked: list[Candidate],
    n: int = 8,
    pool: int = 40,
    max_per_owner: int = 2,
    model: str = "claude-sonnet-5-5",
) -> list[tuple[Candidate, str]]:
    """Claude keeps the top posts whose edit can be rebuilt from the upload's footage."""
    top: list[Candidate] = []
    per: dict[str, int] = {}
    for c in ranked:
        if per.get(c.owner, 0) < max_per_owner:
            top.append(c)
            per[c.owner] = per.get(c.owner, 0) + 1
        if len(top) >= pool:
            break
    if not top:
        return []
    listing = "\n".join(
        f"[{i}] @{c.owner} {c.plays:,} plays, {c.breakout}x its account's normal, "
        f"{c.duration:.0f}s: {c.caption!r}"
        for i, c in enumerate(top)
    )
    picks = claude.parse(
        stage="shortlist",
        model=model,
        system=PROFILE_SYSTEM,
        content=[
            {
                "type": "text",
                "text": f"Upload format: {prof.format}\nWhat can be rebuilt: {prof.rebuildable}\n\n"
                f"Viral posts in this niche, best first:\n{listing}\n\nPick up to {n} whose edit could be "
                "rebuilt shot for shot from the upload's footage. Prefer the higher ones, and prefer "
                "variety: different hooks, text styles and structures. Skip giveaways, reposts and "
                "formats the footage can't supply.",
            }
        ],
        schema=_Picks,
        effort="low",
        max_tokens=4000,
    )
    out: list[tuple[Candidate, str]] = []
    for p in picks.picks[:n]:
        if 0 <= p.index < len(top) and all(top[p.index] is not c for c, _ in out):
            out.append((top[p.index], p.why))
    return out
