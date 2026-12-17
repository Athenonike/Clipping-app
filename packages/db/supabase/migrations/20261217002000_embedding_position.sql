-- Virality brief V1: the feature extractor stores 8 keyframe embeddings per video. `position` keeps their order
-- (signals.visual.keyframe_times[position] is the timestamp). Null for single embeddings.
alter table public.embeddings add column position smallint check (position is null or position >= 0);
