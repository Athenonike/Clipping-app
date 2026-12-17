"""What the brief engine knows about the source video: the brand, the campaign and its scored moments.

Reads only tables on main plus the optional columns workstream 2 adds (moments.kind), so it runs whether or
not the ingest PR has merged. Each moment carries the words spoken inside it, sliced from the word-level
transcript, because hooks must be deliverable by what the clip actually shows and says.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from psycopg import Connection
from psycopg.rows import dict_row


class SourceNotReady(Exception):
    """The video has no moments yet (still processing). Retryable."""


class SourceError(Exception):
    """Bad input that retrying cannot fix."""


@dataclass
class MomentInfo:
    id: str
    start_s: float
    end_s: float
    topic: str
    reason: str
    kind: str = "other"
    energy: float | None = None
    rank: int | None = None
    text: str = ""  # words spoken inside the moment

    @property
    def duration_s(self) -> float:
        return self.end_s - self.start_s


@dataclass
class SourceContext:
    org_id: str
    campaign_id: str
    source_video_id: str
    brand_name: str
    app_category: str | None
    niches: list[str]
    audience: dict[str, Any]
    destination_url: str | None
    platforms: list[str]
    moments: list[MomentInfo] = field(default_factory=list)


def _rows(conn: Connection[Any], sql: str, params: tuple[Any, ...]) -> list[dict[str, Any]]:
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(sql, params)
        return list(cur.fetchall())


def slice_words(words: list[dict[str, Any]], start_s: float, end_s: float) -> str:
    """Words whose midpoint falls inside [start_s, end_s]. Transcript words are {w, s, e, p}."""
    out = []
    for w in words:
        try:
            s, e = float(w.get("s", 0)), float(w.get("e", w.get("s", 0)))
        except (TypeError, ValueError):
            continue
        if start_s <= (s + e) / 2 <= end_s:
            out.append(str(w.get("w", "")).strip())
    return " ".join(x for x in out if x)


def load_source(
    conn: Connection[Any], campaign_id: str, source_video_id: str, max_moments: int = 10
) -> SourceContext:
    head = _rows(
        conn,
        """select sv.org_id, sv.campaign_id, sv.status::text as status, c.target_audience, c.destination_url,
                  c.platforms::text[] as platforms, b.name as brand_name, b.app_category
           from public.source_videos sv
           join public.campaigns c on c.id = sv.campaign_id and c.org_id = sv.org_id
           join public.brands b on b.id = c.brand_id and b.org_id = c.org_id
           where sv.id = %s""",
        (source_video_id,),
    )
    if not head:
        raise SourceError(f"source video {source_video_id} not found or not attached to a campaign")
    h = head[0]
    if str(h["campaign_id"]) != str(campaign_id):
        raise SourceError(f"source video {source_video_id} belongs to another campaign")
    ta = h["target_audience"] or {}
    ctx = SourceContext(
        org_id=str(h["org_id"]),
        campaign_id=str(campaign_id),
        source_video_id=str(source_video_id),
        brand_name=h["brand_name"],
        app_category=h["app_category"],
        niches=[str(n) for n in (ta.get("niches") or []) if n],
        audience=ta,
        destination_url=h["destination_url"],
        platforms=list(h["platforms"] or []),
    )
    # to_jsonb(m) exposes optional columns (kind, from workstream 2) without failing when they are absent.
    rows = _rows(
        conn,
        """select to_jsonb(m) as m from public.moments m
           where m.source_video_id = %s and m.org_id = %s
           order by m.rank nulls last, m.energy_score desc nulls last, m.start_s
           limit %s""",
        (source_video_id, ctx.org_id, max_moments),
    )
    words: list[dict[str, Any]] = []
    tr = _rows(
        conn,
        "select words from public.transcripts where source_video_id = %s and org_id = %s",
        (source_video_id, ctx.org_id),
    )
    if tr and isinstance(tr[0]["words"], list):
        words = tr[0]["words"]
    for r in rows:
        m = r["m"]
        start, end = float(m["start_s"]), float(m["end_s"])
        ctx.moments.append(
            MomentInfo(
                id=str(m["id"]),
                start_s=start,
                end_s=end,
                topic=m.get("topic") or "",
                reason=m.get("reason") or "",
                kind=m.get("kind") or "other",
                energy=m.get("energy_score"),
                rank=m.get("rank"),
                text=slice_words(words, start, end),
            )
        )
    if not ctx.moments:
        raise SourceNotReady(f"source video {source_video_id} has no moments yet (status {h['status']})")
    return ctx
