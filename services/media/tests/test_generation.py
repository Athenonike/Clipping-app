"""Brief engine units: hook writer (template + fake Claude), combiner, brief writer, selector keys."""

from __future__ import annotations

import uuid

from clipping_contracts.models import BriefContent

from media.generation.briefs import build_brief
from media.generation.combine import combine, lengths_for
from media.generation.config import GenerationSettings
from media.generation.fake import FakeWriterClient
from media.generation.source import MomentInfo, SourceContext, slice_words
from media.generation.taxonomy import FORMAT_OPENINGS, HOOK_TYPES
from media.generation.writer import AnthropicWriter, TemplateWriter
from media.scoring.config import ScoringSettings
from media.scoring.retrieval import RetrievalContext
from media.scoring.selector import Candidate, Selector
from media.scoring.similarity import HashingEmbedder, SimilarityModel

TOPICS = ["weekly meal plan", "grocery list", "budget check", "calendar sync", "habit streak", "study timer"]


def _src(n: int = 6) -> SourceContext:
    s = SourceContext(
        org_id=str(uuid.uuid4()),
        campaign_id=str(uuid.uuid4()),
        source_video_id=str(uuid.uuid4()),
        brand_name="Planly",
        app_category="productivity",
        niches=["productivity"],
        audience={"niches": ["productivity"], "age": "18-24"},
        destination_url=None,
        platforms=["tiktok"],
    )
    s.moments = [
        MomentInfo(
            str(uuid.uuid4()), i * 20.0, i * 20.0 + 6 + i, TOPICS[i % 6], "clear result", "demo_result"
        )
        for i in range(n)
    ]
    return s


def test_slice_words_by_midpoint() -> None:
    words = [{"w": "a", "s": 0.0, "e": 0.4}, {"w": "b", "s": 0.9, "e": 1.2}, {"w": "c", "s": 2.0, "e": 2.5}]
    assert slice_words(words, 0.5, 2.1) == "b"
    assert slice_words(words, 0.0, 3.0) == "a b c"


def test_template_writer_covers_all_hook_types() -> None:
    src = _src(1)
    run = TemplateWriter(per_type=2).write(src, RetrievalContext())
    d = run.drafts[src.moments[0].id]
    assert {h.hook_type for h in d.hooks} == set(HOOK_TYPES)
    assert len(d.hooks) == 16
    assert all(h.opening for h in d.hooks)


def test_anthropic_writer_cleans_output_and_tracks_cost() -> None:
    src = _src(3)
    gs = GenerationSettings(gen_model="claude-opus-5-5")
    fake = FakeWriterClient(src)
    run = AnthropicWriter(gs, client=fake).write(src, RetrievalContext(niches=["productivity"]))
    assert run.calls == 3 and run.failed_calls == 0
    assert run.cost_usd > 0
    for d in run.drafts.values():
        texts = [h.text.lower() for h in d.hooks]
        assert len(texts) == len(set(texts))  # duplicate dropped
        per_type = {t: sum(h.hook_type == t for h in d.hooks) for t in HOOK_TYPES}
        assert max(per_type.values()) <= 2  # extra hook beyond the cap dropped
        assert all(len(h.on_screen_text.split()) <= 8 for h in d.hooks)  # trimmed
        assert d.comment_keyword == "PLANIT"
    kw = fake.kwargs[0]
    assert kw["output_config"] == {"effort": "medium"}
    assert kw["fallbacks"] == "default"
    assert kw["system"][1]["cache_control"] == {"type": "ephemeral"}
    assert "Planly" in kw["system"][1]["text"]


def test_anthropic_writer_falls_back_per_moment() -> None:
    src = _src(3)
    fake = FakeWriterClient(src, fail_moments={TOPICS[1]})
    run = AnthropicWriter(GenerationSettings(), client=fake).write(src, RetrievalContext())
    assert run.failed_calls == 1
    assert len(run.drafts) == 3  # the failed moment still has template hooks
    assert any("template fallback" in n for n in run.notes)


def test_combine_hits_target_with_valid_structure() -> None:
    src = _src(6)
    run = TemplateWriter().write(src, RetrievalContext())
    cands = combine(src.moments, run.drafts, target=300)
    assert 250 <= len(cands) <= 300
    for c in cands:
        assert c.opening in FORMAT_OPENINGS[c.format]
        assert c.length_s >= c.moment.duration_s
    assert len({c.format for c in cands}) == 6
    assert len({c.opening for c in cands}) >= 6
    # Plenty of distinct structures to pick 40 from.
    assert len({c.structure_key for c in cands}) >= 60
    # Every written hook is used at least once.
    used = {(c.moment.id, c.hook_index) for c in cands}
    assert len(used) == sum(len(d.hooks) for d in run.drafts.values())


def test_combine_small_input_and_lengths() -> None:
    src = _src(1)
    run = TemplateWriter(per_type=1).write(src, RetrievalContext())
    cands = combine(src.moments, run.drafts, target=300)
    assert len(cands) == 8 * 4  # 8 hooks, at most 4 formats each
    tight, full = lengths_for(MomentInfo("m", 0, 30, "", ""))
    assert tight == 20 and full == 42


def test_brief_matches_contract() -> None:
    src = _src(1)
    run = TemplateWriter().write(src, RetrievalContext())
    for c in combine(src.moments, run.drafts, target=60):
        b = build_brief(c, source_video_id=src.source_video_id, brand="Planly", keyword="PLAN")
        BriefContent.model_validate(b)
        assert b["hook_line"] == c.hook.text
        assert b["source_clip"]["start_s"] == c.moment.start_s
        assert b["shots"][0]["description"].startswith("Opening")
        assert "#ad" in b["disclosure"]
        assert b["tracking"]["link_placeholder"] == "{tracking_link}"
        timed = sum(s.get("duration_s", 0) for s in b["shots"])
        assert abs(timed - c.length_s) < 0.6


def test_selector_never_repeats_an_exclusive_key() -> None:
    n = 30
    cands = [
        Candidate(
            variant_id=uuid.uuid4(),
            hook_type=HOOK_TYPES[i % 8],
            format=["skit", "clip_edit", "green_screen"][i % 3],
            moment_id=f"m{i % 2}",
            text=f"completely different hook number {i} about thing {i * 7}",
            passes_rubric=True,
            predicted_lift=0.1,
            uncertainty=0.8,
            exclusive=(f"structure:m{i % 2}|o|{['skit', 'clip_edit', 'green_screen'][i % 3]}",),
        )
        for i in range(n)
    ]
    s = ScoringSettings()
    sim = SimilarityModel(
        [c.text for c in cands],
        [c.moment_id for c in cands],
        [c.format for c in cands],
        s,
        embedder=HashingEmbedder(),
    )
    sel = Selector(cands, sim, s).pick(10, seed=3)
    # Only 2 moments x 3 formats = 6 distinct structures exist, so at most 6 slots can be filled.
    by_id = {c.variant_id: c for c in cands}
    keys = [by_id[p.variant_id].exclusive[0] for p in sel.picks]
    assert 1 < len(keys) <= 6
    assert len(keys) == len(set(keys))
    assert sel.unfilled == 10 - len(keys)
