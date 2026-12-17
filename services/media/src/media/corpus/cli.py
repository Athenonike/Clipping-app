"""media-corpus: run the pattern library by hand or from cron.

    media-corpus sweep [--loop 3600]           enqueue due jobs (collect/refresh daily, build weekly)
    media-corpus collect youtube [--niche ai_tools] [--max-units 500]
    media-corpus collect instagram [--account fitness:somecoach]
    media-corpus collect instagram --via apify [--niche ai_tools] [--max-units 300]   (scraper, see apify.py)
    media-corpus import-apify --niche productivity reels.json [--profiles details.json]
        store Apify Instagram Scraper output fetched elsewhere (console, MCP connector, saved dataset)
    media-corpus refresh                        refresh raw fields due soon; purge what expired
    media-corpus build [--min-support 15]       mine patterns now (prints the held-out check)
    media-corpus stats                          corpus counts and the active patterns
    media-corpus import-manual examples.csv     hand-logged examples (no expiry):
        platform,url,niche,hook,is_viral[,account,duration_s]

collect/refresh/build run inline (not through the queue); extract.features jobs they create still need
`media-worker`. With CORPUS_FAKE_APIS=1 everything runs against a made-up world.
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import sys
import time
from typing import Any

import psycopg

from .. import corpus
from ..config import get_settings
from .build import build_patterns
from .collect import collect_instagram, collect_youtube
from .collect_apify import collect_instagram_scraper, import_items
from .niches import NICHES, get_niche
from .patterns import MiningParams
from .refresh import refresh
from .store import PublicRecord, enqueue_features, upsert
from .sweep import sweep
from .writeup import get_writer


def _print(x: Any) -> None:
    print(json.dumps(x, indent=2, default=str))


def _stats(conn: psycopg.Connection[Any]) -> dict[str, Any]:
    by = conn.execute(
        "select platform::text, coalesce(source, '?'), coalesce(niche, '?'), count(*),"
        " count(*) filter (where is_viral), count(*) filter (where is_viral = false),"
        " count(*) filter (where purged_at is not null) from public.public_videos"
        " group by 1, 2, 3 order by 1, 2, 3"
    ).fetchall()
    pats = conn.execute(
        "select coalesce(niche, 'all'), name, viral_ratio, stats->>'kind' from public.patterns where active"
        " order by 1, viral_ratio desc"
    ).fetchall()
    return {
        "corpus": [
            dict(zip(("platform", "source", "niche", "videos", "viral", "normal", "purged"), r, strict=True))
            for r in by
        ],
        "patterns": [f"[{n}] {k} {r:.2f}x {name}" for n, name, r, k in pats],
    }


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    ap = argparse.ArgumentParser(prog="media-corpus")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sw = sub.add_parser("sweep")
    sw.add_argument("--loop", type=int, default=0, help="seconds between sweeps; 0 = once")
    co = sub.add_parser("collect")
    co.add_argument("platform", choices=["youtube", "instagram"])
    co.add_argument("--niche", choices=list(NICHES))
    co.add_argument("--max-units", type=int, help="YouTube units / Instagram calls / Apify results")
    co.add_argument("--via", choices=["official", "apify"], default="official")
    co.add_argument("--account", action="append", default=[], help="niche:handle for Business Discovery")
    rf = sub.add_parser("refresh")
    rf.add_argument("--limit", type=int, default=5000)
    bd = sub.add_parser("build")
    bd.add_argument("--min-support", type=int, default=15)
    bd.add_argument("--bootstrap", type=int, default=400)
    sub.add_parser("stats")
    ia = sub.add_parser("import-apify")
    ia.add_argument("--niche", required=True, choices=list(NICHES))
    ia.add_argument("reels", help="JSON array of profile Reels items")
    ia.add_argument("--profiles", help="JSON array of profile-details items (follower counts, private flag)")
    im = sub.add_parser("import-manual")
    im.add_argument("csv")
    a = ap.parse_args(argv)

    s = corpus.get_corpus_settings()
    url = get_settings().database_url
    with psycopg.connect(url) as conn, psycopg.connect(url, autocommit=True) as lc:
        if a.cmd == "sweep":
            while True:
                _print({"enqueued": sweep(conn, s)})
                if not a.loop:
                    return 0
                time.sleep(a.loop)
        if a.cmd == "collect":
            led = corpus.ledger(lc, s, a.max_units)
            niches = [get_niche(a.niche)] if a.niche else None
            extra: dict[str, list[str]] = {}
            for x in a.account:
                n, _, h = x.partition(":")
                extra.setdefault(get_niche(n).key, []).append(h.lstrip("@"))
            if a.via == "apify":
                if a.platform != "instagram":
                    ap.error("--via apify is only for instagram")
                res = collect_instagram_scraper(conn, corpus.scraper_client(s, led), s, niches, extra)
            elif a.platform == "youtube":
                res = collect_youtube(conn, corpus.youtube_client(s, led), s, niches)
            else:
                res = collect_instagram(conn, corpus.instagram_client(s, led), s, niches, extra)
            conn.commit()
            _print({"units": led.spent, **res.as_dict()})
        elif a.cmd == "refresh":
            led = corpus.ledger(lc, s)
            yt = corpus.youtube_client(s, led) if s.corpus_fake_apis or s.youtube_api_key else None
            ig = (
                corpus.instagram_client(s, led)
                if s.corpus_fake_apis or (s.instagram_user_id and s.instagram_access_token)
                else None
            )
            out = refresh(conn, s, yt, ig, a.limit)
            conn.commit()
            _print({"units": led.spent, **out.as_dict()})
        elif a.cmd == "build":
            summary = build_patterns(
                conn, get_writer(s), MiningParams(min_support=a.min_support, bootstrap=a.bootstrap)
            )
            conn.commit()
            _print(summary)
            _print(_stats(conn)["patterns"])
        elif a.cmd == "stats":
            _print(_stats(conn))
        elif a.cmd == "import-apify":
            with open(a.reels) as f:
                reels = json.load(f)
            profiles: list[Any] = []
            if a.profiles:
                with open(a.profiles) as f:
                    profiles = json.load(f)
            out_res = import_items(conn, s, a.niche, reels, profiles)
            conn.commit()
            _print(out_res.as_dict())
        elif a.cmd == "import-manual":
            n = 0
            with open(a.csv, newline="") as f:
                for row in csv.DictReader(f):
                    rec = PublicRecord(
                        platform=row["platform"],
                        platform_video_id=row.get("id") or row["url"],
                        source="manual",
                        niche=row.get("niche") or None,
                        account_platform_id=f"manual:{row['account']}" if row.get("account") else None,
                        account_handle=row.get("account") or None,
                        url=row["url"],
                        title=row.get("hook") or None,
                        caption=None,
                        published_at=None,
                        duration_s=float(row["duration_s"]) if row.get("duration_s") else None,
                    )
                    pid, inserted = upsert(conn, rec, s.corpus_raw_ttl_days)
                    flag = (row.get("is_viral") or "").strip().lower()
                    conn.execute(
                        "update public.public_videos set raw_expires_at = null, is_viral = %s where id = %s",
                        ({"true": True, "1": True, "false": False, "0": False}.get(flag), pid),
                    )
                    if inserted:
                        enqueue_features(conn, pid)
                    n += 1
            conn.commit()
            _print({"imported": n})
    return 0


if __name__ == "__main__":
    sys.exit(main())
