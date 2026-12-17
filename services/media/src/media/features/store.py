"""Database side of the extract.features job: load a subject, save its feature row and embeddings."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from psycopg import Connection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .extract import FeatureRow
from .inputs import KnownAnalysis, KnownTranscript, SubjectInput, Word

# Kinds this extractor owns for a subject; re-running replaces them.
OWNED_KINDS = ("transcript", "caption", "hook", "keyframe", "video", "audio")


class SubjectNotFound(Exception):
    pass


@dataclass
class LoadedSubject:
    input: SubjectInput
    r2_key: str | None  # where the video lives; None for metadata-only subjects
    # Public Reels collected through the Apify scraper: the Instagram CDN file, fetched to a temp dir for one
    # extraction and never stored. The signed URL expires within days; then the subject is metadata-only.
    video_url: str | None = None


# Only these hosts are fetched (the URL comes from scraped data, so never follow it anywhere else).
VIDEO_URL_HOSTS = (".cdninstagram.com", ".fbcdn.net")


def allowed_video_url(url: Any) -> str | None:
    if not isinstance(url, str):
        return None
    from urllib.parse import urlparse

    u = urlparse(url)
    host = (u.hostname or "").lower()
    if u.scheme != "https" or not any(host.endswith(h) for h in VIDEO_URL_HOSTS):
        return None
    return url


def _one(conn: Connection[Any], sql: str, params: tuple[Any, ...]) -> dict[str, Any] | None:
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(sql, params)
        return cur.fetchone()


def _transcript(conn: Connection[Any], source_video_id: str) -> KnownTranscript | None:
    row = _one(
        conn,
        "select text, words, language, model from public.transcripts where source_video_id = %s",
        (source_video_id,),
    )
    if row is None:
        return None
    words = [
        Word(w=str(x.get("w", "")), s=float(x["s"]), e=float(x["e"]), p=x.get("p"))
        for x in row["words"] or []
        if "s" in x and "e" in x
    ]
    return KnownTranscript(text=row["text"], words=words, language=row["language"], model=row["model"])


def load_subject(conn: Connection[Any], subject_type: str, subject_id: str) -> LoadedSubject:
    if subject_type == "source_video":
        row = _one(
            conn,
            "select org_id, r2_key, normalized_r2_key, analysis from public.source_videos where id = %s",
            (subject_id,),
        )
        if row is None:
            raise SubjectNotFound(f"source_video {subject_id}")
        analysis = row["analysis"] or {}
        return LoadedSubject(
            SubjectInput(
                subject_type,
                subject_id,
                str(row["org_id"]),
                transcript=_transcript(conn, subject_id),
                analysis=KnownAnalysis.from_analysis_json(analysis) if analysis else None,
            ),
            row["normalized_r2_key"] or row["r2_key"],
        )

    if subject_type in ("submission", "post"):
        if subject_type == "submission":
            sql = """
                select s.org_id, s.r2_key, s.creator_id, b.content->>'caption' as caption,
                       null::uuid as social_account_id, null::public.platform as platform,
                       null::timestamptz as posted_at
                from public.submissions s
                join public.assignments a on a.id = s.assignment_id
                left join public.briefs b on b.id = a.brief_id
                where s.id = %s"""
        else:
            sql = """
                select p.org_id, s.r2_key, p.creator_id, b.content->>'caption' as caption,
                       p.social_account_id, p.platform, p.posted_at
                from public.posts p
                join public.assignments a on a.id = p.assignment_id
                left join public.submissions s on s.id = p.submission_id
                left join public.briefs b on b.id = a.brief_id
                where p.id = %s"""
        row = _one(conn, sql, (subject_id,))
        if row is None:
            raise SubjectNotFound(f"{subject_type} {subject_id}")
        si = SubjectInput(
            subject_type,
            subject_id,
            str(row["org_id"]),
            caption=row["caption"],
            platform=row["platform"],
            posted_at=row["posted_at"],
        )
        creator = _one(conn, "select niches from public.creators where id = %s", (row["creator_id"],))
        si.niche = list((creator or {}).get("niches") or [])
        if row["social_account_id"] is not None:
            _account_context(conn, si, row["social_account_id"], subject_id)
        return LoadedSubject(si, row["r2_key"])

    if subject_type == "public_video":
        row = _one(
            conn,
            "select platform, title, caption, published_at, stats from public.public_videos where id = %s",
            (subject_id,),
        )
        if row is None:
            raise SubjectNotFound(f"public_video {subject_id}")
        stats = row["stats"] or {}
        followers = (
            stats.get("account_followers") or stats.get("followers_count") or stats.get("subscriber_count")
        )
        median = stats.get("account_median_views")
        return LoadedSubject(
            SubjectInput(
                subject_type,
                subject_id,
                None,
                caption=row["caption"],
                title=row["title"],
                platform=row["platform"],
                posted_at=row["published_at"],
                followers=int(followers) if followers is not None else None,
                median_views_last20=float(median) if median is not None else None,
            ),
            None,  # official APIs do not hand out video files
            allowed_video_url(stats.get("video_url")),  # scraper rows (CORPUS_APIFY_ANALYZE_VIDEO)
        )
    raise SubjectNotFound(f"unsupported subject_type {subject_type}")


def _account_context(conn: Connection[Any], si: SubjectInput, social_account_id: Any, post_id: str) -> None:
    acct = _one(conn, "select follower_count from public.social_accounts where id = %s", (social_account_id,))
    si.followers = (acct or {}).get("follower_count")
    base = _one(
        conn,
        "select median_views_72h from public.creator_baselines where social_account_id = %s"
        " and (%s::timestamptz is null or computed_at <= %s::timestamptz)"
        " order by computed_at desc limit 1",
        (social_account_id, si.posted_at, si.posted_at),
    )
    si.median_views_last20 = (base or {}).get("median_views_72h")
    if si.posted_at is not None:
        prev = _one(
            conn,
            "select max(posted_at) as prev from public.posts where social_account_id = %s and posted_at < %s"
            " and id <> %s",
            (social_account_id, si.posted_at, post_id),
        )
        si.previous_post_at = (prev or {}).get("prev")
        since: datetime = si.posted_at - timedelta(days=28)
        cnt = _one(
            conn,
            "select count(*) as n from public.posts where social_account_id = %s and posted_at >= %s"
            " and posted_at < %s",
            (social_account_id, since, si.posted_at),
        )
        si.posts_per_week = round(int((cnt or {}).get("n") or 0) / 4, 3)


def _vector_literal(v: list[float]) -> str:
    return "[" + ",".join(f"{x:.7g}" for x in v) + "]"


def save(conn: Connection[Any], subject: SubjectInput, row: FeatureRow) -> str:
    """Upsert the video_features row for (subject, version); replace this extractor's embeddings."""
    out = conn.execute(
        """
        insert into public.video_features
          (org_id, subject_type, subject_id, extractor_version, hook_type, structure, signals)
        values (%s, %s, %s, %s, %s, %s, %s)
        on conflict (subject_type, subject_id, extractor_version) do update
          set hook_type = excluded.hook_type, structure = excluded.structure, signals = excluded.signals,
              org_id = excluded.org_id, created_at = now()
        returning id""",
        (
            subject.org_id,
            subject.subject_type,
            subject.subject_id,
            row.signals.provenance.extractor_version,
            row.hook_type,
            row.structure,
            Jsonb(row.signals.model_dump(mode="json")),
        ),
    ).fetchone()
    assert out is not None
    conn.execute(
        "delete from public.embeddings where subject_type = %s and subject_id = %s and kind = any(%s)",
        (subject.subject_type, subject.subject_id, list(OWNED_KINDS)),
    )
    with conn.cursor() as cur:
        cur.executemany(
            "insert into public.embeddings"
            " (org_id, subject_type, subject_id, kind, model, dims, position, embedding)"
            " values (%s, %s, %s, %s, %s, %s, %s, %s::extensions.vector)",
            [
                (
                    subject.org_id,
                    subject.subject_type,
                    subject.subject_id,
                    e.kind,
                    e.model,
                    len(e.vector),
                    e.index,
                    _vector_literal(e.vector),
                )
                for e in row.embeddings
            ],
        )
    return str(out[0])
