"""Virality brief V4: score(variant) and the brief selector.

    scorer = StageAScorer(get_scoring_settings())
    result = scorer.score(variant, ctx)            # ScoreResult (contracts)
    outcome = score_and_select(conn, batch_id)     # whole generation batch: predictions, picks, arms

See README.md in this folder.
"""

from .config import ScoringSettings, get_scoring_settings
from .retrieval import DbRetriever, RetrievalContext, Retriever, StaticRetriever
from .scorer import BatchScores, Scorer, StageAScorer, passes
from .selector import Candidate, Pick, Selection, Selector
from .service import BatchOutcome, score_and_select

__all__ = [
    "BatchOutcome",
    "BatchScores",
    "Candidate",
    "DbRetriever",
    "Pick",
    "RetrievalContext",
    "Retriever",
    "Scorer",
    "ScoringSettings",
    "Selection",
    "Selector",
    "StageAScorer",
    "StaticRetriever",
    "get_scoring_settings",
    "passes",
    "score_and_select",
]
