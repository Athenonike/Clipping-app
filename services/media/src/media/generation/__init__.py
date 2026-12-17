"""Brief engine (workstream 3): one source video's moments in, 30-50 distinct, scored draft briefs out.

    result = generate_briefs(conn, campaign_id, source_video_id)   # the generate.briefs job body

Generation lives here (hook writer, combiner, brief writer); scoring and selection are the V4 scorer in
media.scoring, called through score_and_select. See README.md in this folder.
"""

from .combine import CandidateDraft, combine
from .config import GenerationSettings, get_generation_settings
from .pipeline import GenerationError, GenerationResult, generate_briefs
from .source import SourceContext, SourceError, SourceNotReady, load_source
from .writer import AnthropicWriter, HookWriter, TemplateWriter, get_writer

__all__ = [
    "AnthropicWriter",
    "CandidateDraft",
    "GenerationError",
    "GenerationResult",
    "GenerationSettings",
    "HookWriter",
    "SourceContext",
    "SourceError",
    "SourceNotReady",
    "TemplateWriter",
    "combine",
    "generate_briefs",
    "get_generation_settings",
    "get_writer",
    "load_source",
]
