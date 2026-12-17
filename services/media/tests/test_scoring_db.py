"""score_and_select against a migrated database (MEDIA_DB_TESTS=1)."""

from __future__ import annotations

import json
import random

import psycopg
import pytest

from media.scoring.config import ScoringSettings
from media.scoring.judge import RulesJudge
from media.scoring.retrieval import DbRetriever
from media.scoring.scorer import StageAScorer
from media.scoring.service import BatchError, score_and_select
from media.scoring.similarity import HashingEmbedder
from media.scoring.synthetic import FORMATS, HOOKS, PAINS, THINGS


def _seed(conn: psycopg.Connection, n: int = 60) -> tuple[str, str]:
    org = conn.execute(
        "insert into orgs (kind, name) values ('brand', 'Scoring test') returning id"
    ).fetchone()
    assert org
    o = org[0]
    brand = conn.execute(
        "insert into brands (org_id, name) values (%s, 'Planly') returning id", (o,)
    ).fetchone()
    assert brand
    camp = conn.execute(
        "insert into campaigns (org_id, brand_id, name, target_audience) values (%s, %s, 'C', %s)"
        " returning id",
        (o, brand[0], json.dumps({"niches": ["productivity"]})),
    ).fetchone()
    assert camp
    sv = conn.execute(
        "insert into source_videos (org_id, campaign_id, r2_key, status) values (%s, %s, %s,"
        " 'ready') returning id",
        (o, camp[0], f"orgs/{o}/source/s.mp4"),
    ).fetchone()
    assert sv
    moments = [
        conn.execute(
            "insert into moments (org_id, source_video_id, start_s, end_s) values (%s, %s, %s, %s)"
            " returning id",
            (o, sv[0], i * 10, i * 10 + 8),
        ).fetchone()[0]  # type: ignore[index]
        for i in range(4)
    ]
    for i, m in enumerate(moments):
        conn.execute(
            "insert into embeddings (org_id, subject_type, subject_id, kind, model, dims, embedding)"
            " values (%s, 'moment', %s, 'moment', 'test', 3, %s::extensions.vector)",
            (o, m, str([1.0, float(i), 0.0])),
        )
    batch = conn.execute(
        "insert into generation_batches (org_id, campaign_id, source_video_id, params)"
        ' values (%s, %s, %s, \'{"generator": "test"}\') returning id',
        (o, camp[0], sv[0]),
    ).fetchone()
    assert batch
    rng = random.Random(1)
    types = list(HOOKS)
    for i in range(n):
        ht = types[i % len(types)]
        text = rng.choice(HOOKS[ht]).format(thing=rng.choice(THINGS), pain=rng.choice(PAINS), app="Planly")
        m = moments[i % len(moments)]
        h = conn.execute(
            "insert into hooks (org_id, moment_id, batch_id, text, hook_type) values (%s, %s, %s,"
            " %s, %s) returning id",
            (o, m, batch[0], text, ht),
        ).fetchone()
        assert h
        conn.execute(
            "insert into variants (org_id, campaign_id, batch_id, moment_id, hook_id, format,"
            " length_s, caption_text)"
            " values (%s, %s, %s, %s, %s, %s, %s, %s)",
            (o, camp[0], batch[0], m, h[0], FORMATS[i % len(FORMATS)], 20, text),
        )
    # V2-shaped rows: an active pattern and a viral public example.
    conn.execute(
        "insert into patterns (name, cluster_key, viral_ratio, active) values ('List hook',"
        " 'hook_type=list', 1.8, true)"
        " on conflict do nothing"
    )
    has_niche = conn.execute(
        "select exists (select 1 from information_schema.columns"
        " where table_name = 'public_videos' and column_name = 'niche')"
    ).fetchone()
    cols, vals = "platform, platform_video_id, title, is_viral", "'youtube', %s, %s, true"
    if has_niche and has_niche[0]:  # V2 adds public_videos.niche; examples are filtered by campaign niche
        cols, vals = cols + ", niche", vals + ", 'productivity'"
    pv = conn.execute(
        f"insert into public_videos ({cols}) values ({vals}) returning id",
        (f"yt-{batch[0]}", "3 apps that saved my budget"),
    ).fetchone()
    assert pv
    conn.commit()
    return str(o), str(batch[0])


def test_score_and_select_writes_predictions_picks_and_batch_params(db_url: str) -> None:
    s = ScoringSettings(anthropic_api_key=None, scorer_judge="rules")  # type: ignore[call-arg]
    with psycopg.connect(db_url) as conn:
        org, batch = _seed(conn)
        out = score_and_select(
            conn,
            batch,
            target_count=20,
            random_share=0.5,
            explore_share=0.2,
            seed=42,
            s=s,
            scorer=StageAScorer(s, judge=RulesJudge()),
            retriever=DbRetriever(conn, s),
            embedder=HashingEmbedder(),
        )
        conn.commit()
        assert out.candidates == 60 and len(out.selection.picks) == 20
        assert out.selection.filled == {"model": 8, "random": 10, "explore": 2}
        # Outcome tracking (V3) is merged, so own-history retrieval runs instead of noting it is missing.
        assert not any("post_outcome_labels not present" in n for n in out.scores.notes)

        n_pred = conn.execute(
            "select count(*) from predictions p join variants v on v.id = p.variant_id where v.batch_id = %s",
            (batch,),
        ).fetchone()
        assert n_pred and n_pred[0] == 60
        rows = conn.execute(
            "select status::text, selection_arm::text, count(*), min(selection_rank), max(selection_rank)"
            " from variants where batch_id = %s group by 1, 2 order by 1, 2",
            (batch,),
        ).fetchall()
        got = {(r[0], r[1]): (r[2], r[3], r[4]) for r in rows}
        assert got[("discarded", None)] == (40, None, None)
        assert got[("selected", "model")][0] == 8
        assert got[("selected", "random")][0] == 10
        assert got[("selected", "explore")][0] == 2
        ranks = conn.execute(
            "select array_agg(selection_rank order by selection_rank) from variants"
            " where batch_id = %s and status = 'selected'",
            (batch,),
        ).fetchone()
        assert ranks and ranks[0] == list(range(1, 21))

        b = conn.execute(
            "select scorer_version, candidate_count, selected_count, params from generation_batches"
            " where id = %s",
            (batch,),
        ).fetchone()
        assert b and b[0] == "scorer-A:rubric-a1+rules" and b[1] == 60 and b[2] == 20
        params = b[3]
        assert params["generator"] == "test"  # merged, not replaced
        sel = params["selection"]
        assert sel["seed"] == 42 and sel["random_share"] == 0.5 and sel["explore_share"] == 0.2
        assert sel["slots"] == {"model": 8, "random": 10, "explore": 2}
        assert params["scoring"]["judge"] == "rules"

        live = conn.execute(
            "select status::text from model_versions where name = 'scorer' and version = %s", (b[0],)
        ).fetchone()
        assert live and live[0] in ("live", "shadow")

        pid = out.prediction_ids[str(out.selection.picks[0].variant_id)]
        pr = conn.execute("select rubric, band::text from predictions where id = %s", (pid,)).fetchone()
        assert pr and "overall" in pr[0] and pr[1] in ("low", "medium", "high")

        with pytest.raises(BatchError):
            score_and_select(conn, batch, s=s, scorer=StageAScorer(s, judge=RulesJudge()))


def test_retriever_reads_patterns_and_viral_examples(db_url: str) -> None:
    s = ScoringSettings(anthropic_api_key=None)  # type: ignore[call-arg]
    with psycopg.connect(db_url) as conn:
        _, batch = _seed(conn, n=8)
        camp, sv = conn.execute(
            "select campaign_id, source_video_id from generation_batches where id = %s", (batch,)
        ).fetchone()  # type: ignore[misc]
        ctx = DbRetriever(conn, s).context(str(camp), str(sv))
        assert ctx.niches == ["productivity"]
        assert any(p.cluster_key == "hook_type=list" for p in ctx.patterns)
        assert any("saved my budget" in e.text for e in ctx.viral_examples)
