"""generate.briefs end to end against a migrated database (MEDIA_DB_TESTS=1).

Moments + transcript in -> ~300 candidates -> scored, distinct 40 -> draft briefs. Uses the template writer or
the fake Claude client and the offline rules judge: plumbing and distinctness are tested here, hook quality
is not (that needs a real API key and, in the end, the V5 online test).
"""

from __future__ import annotations

import json
import uuid

import psycopg
import pytest

from media.generation.checklist import review
from media.generation.config import GenerationSettings
from media.generation.fake import FakeWriterClient
from media.generation.pipeline import GenerationResult, batch_rows, generate_briefs
from media.generation.source import SourceNotReady, load_source
from media.generation.writer import AnthropicWriter
from media.handlers import JobContext, get_handler
from media.scoring.config import ScoringSettings
from media.scoring.judge import RulesJudge
from media.scoring.retrieval import RetrievalContext, StaticRetriever
from media.scoring.scorer import StageAScorer
from media.scoring.similarity import HashingEmbedder

TOPICS = [
    ("meal plan in one tap", "demo_result"),
    ("grocery list from a photo", "demo_result"),
    ("rent split argument", "problem"),
    ("budget before and after", "before_after"),
    ("streak saved at midnight", "story"),
    ("roommate reacts to the bill", "reaction"),
]


def _seed(conn: psycopg.Connection, moments: bool = True) -> tuple[str, str]:
    o = conn.execute("insert into orgs (kind, name) values ('brand', 'Gen test') returning id").fetchone()[0]  # type: ignore[index]
    brand = conn.execute(
        "insert into brands (org_id, name, app_category) values (%s, 'Planly', 'productivity') returning id",
        (o,),
    ).fetchone()[0]  # type: ignore[index]
    camp = conn.execute(
        "insert into campaigns (org_id, brand_id, name, target_audience) values (%s, %s, 'C', %s)"
        " returning id",
        (o, brand, json.dumps({"niches": ["productivity"], "age": "18-24"})),
    ).fetchone()[0]  # type: ignore[index]
    sv = conn.execute(
        "insert into source_videos (org_id, campaign_id, r2_key, status) values (%s, %s, %s, 'ready')"
        " returning id",
        (o, camp, f"orgs/{o}/source/{uuid.uuid4()}.mp4"),
    ).fetchone()[0]  # type: ignore[index]
    words = [{"w": f"word{i}", "s": i * 0.5, "e": i * 0.5 + 0.4, "p": 0.9} for i in range(260)]
    conn.execute(
        "insert into transcripts (org_id, source_video_id, text, words) values (%s, %s, 'x', %s)",
        (o, sv, json.dumps(words)),
    )
    if moments:
        for i, (topic, _kind) in enumerate(TOPICS):
            conn.execute(
                "insert into moments (org_id, source_video_id, start_s, end_s, topic, reason, energy_score,"
                " rank) values (%s, %s, %s, %s, %s, 'clear payoff', %s, %s)",
                (o, sv, i * 20, i * 20 + 6 + i, topic, 0.5 + i / 20, i + 1),
            )
    conn.commit()
    return str(camp), str(sv)


def _settings() -> tuple[GenerationSettings, ScoringSettings]:
    gs = GenerationSettings(gen_writer="template", anthropic_api_key=None)
    ss = ScoringSettings(anthropic_api_key=None, scorer_judge="rules")
    return gs, ss


def _run(conn: psycopg.Connection, camp: str, sv: str, **kw: object) -> GenerationResult:
    gs, ss = _settings()
    res = generate_briefs(
        conn,
        camp,
        sv,
        seed=7,
        gs=gs,
        ss=ss,
        scorer=StageAScorer(ss, judge=RulesJudge()),
        retriever=StaticRetriever(RetrievalContext(niches=["productivity"])),
        embedder=HashingEmbedder(),
        **kw,  # type: ignore[arg-type]
    )
    assert isinstance(res, GenerationResult)
    return res


def test_load_source_slices_transcript(db_url: str) -> None:
    with psycopg.connect(db_url) as conn:
        camp, sv = _seed(conn)
        src = load_source(conn, camp, sv)
        assert src.brand_name == "Planly" and src.niches == ["productivity"]
        assert [m.topic for m in src.moments] == [t for t, _ in TOPICS]
        assert src.moments[0].text.startswith("word0 word1")
        assert src.moments[0].kind == "other"  # column absent before workstream 2 merges, or defaulted


def test_generate_briefs_end_to_end(db_url: str) -> None:
    with psycopg.connect(db_url) as conn:
        camp, sv = _seed(conn)
        res = _run(conn, camp, sv, job_id="job-1")
        conn.commit()
        assert 250 <= res.candidates <= 300
        assert res.selected == len(res.brief_ids) == 40

        rows = batch_rows(conn, res.batch_id)
        chk = review(rows)
        assert chk.ok, chk.failed
        arms = {r["arm"] for r in rows}
        assert arms <= {"model", "random", "explore"} and "random" in arms

        b = conn.execute(
            "select status::text, candidate_count, selected_count, params, completed_at"
            " from generation_batches where id = %s",
            (res.batch_id,),
        ).fetchone()
        assert b and b[0] == "succeeded" and b[1] == res.candidates and b[2] == 40 and b[4] is not None
        assert b[3]["job_id"] == "job-1"
        assert b[3]["generation"]["briefs"] == 40 and b[3]["selection"]["seed"] == 7
        n = conn.execute(
            "select count(*) filter (where status = 'draft'), count(*) filter (where prediction_id is null)"
            " from briefs where campaign_id = %s",
            (camp,),
        ).fetchone()
        assert n == (40, 0)
        hooks = conn.execute(
            "select count(*), count(distinct hook_type), bool_and(first_shot is not null)"
            " from hooks where batch_id = %s",
            (res.batch_id,),
        ).fetchone()
        assert hooks and hooks[0] == 6 * 16 and hooks[1] == 8 and hooks[2]
        assert conn.execute(
            "select count(*) from variants where batch_id = %s and opening is null", (res.batch_id,)
        ).fetchone() == (0,)

        # Retried job after commit: returns the finished batch, writes nothing new.
        again = generate_briefs(conn, camp, sv, job_id="job-1", gs=_settings()[0], ss=_settings()[1])
        assert again == res.batch_id


def test_generate_briefs_with_fake_claude_writer(db_url: str) -> None:
    with psycopg.connect(db_url) as conn:
        camp, sv = _seed(conn)
        src = load_source(conn, camp, sv)
        writer = AnthropicWriter(
            GenerationSettings(), client=FakeWriterClient(src, fail_moments={TOPICS[2][0]})
        )
        res = _run(conn, camp, sv, writer=writer)
        conn.commit()
        assert res.writer.calls == 6 and res.writer.failed_calls == 1
        assert res.writer.cost_usd > 0
        assert review(batch_rows(conn, res.batch_id)).ok
        kw = conn.execute(
            "select content->>'cta' from briefs b join variants v on v.id = b.variant_id"
            " where v.batch_id = %s and v.cta_type = 'comment_keyword' limit 1",
            (res.batch_id,),
        ).fetchone()
        assert kw is None or "PLANIT" in kw[0] or "BUDGET" in kw[0] or kw[0].count('"') == 2


def test_not_ready_and_handler(db_url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    with psycopg.connect(db_url) as conn:
        camp, sv = _seed(conn, moments=False)
        with pytest.raises(SourceNotReady):
            _run(conn, camp, sv)
        conn.rollback()

        camp, sv = _seed(conn)
        fn = get_handler("generate.briefs")
        assert fn is not None
        from clipping_contracts.models import GenerateBriefsPayload

        ctx = JobContext(
            job_id=uuid.uuid4(), org_id=None, attempt=1, worker_id="t", conn=conn, heartbeat=lambda: True
        )
        monkeypatch.setenv("GEN_WRITER", "template")
        monkeypatch.setenv("SCORER_JUDGE", "rules")
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
        from media.generation.config import get_generation_settings
        from media.scoring.config import get_scoring_settings

        get_generation_settings.cache_clear()
        get_scoring_settings.cache_clear()
        payload = GenerateBriefsPayload.model_validate(
            {"campaign_id": camp, "source_video_id": sv, "target_count": 30}
        )
        out = fn(payload, ctx)
        conn.commit()
        assert isinstance(out, dict) and out["briefs"] == 30
        get_generation_settings.cache_clear()
        get_scoring_settings.cache_clear()
