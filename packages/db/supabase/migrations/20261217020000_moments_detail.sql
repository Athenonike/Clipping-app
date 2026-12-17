-- Workstream 2 (ingest and moments): two descriptive columns on moments for the hook writer and the
-- learning loop. Additive only; no existing column changes.
alter table public.moments
  add column kind text not null default 'other'
    check (kind in ('demo_result', 'surprising_claim', 'before_after', 'problem', 'how_to', 'reaction', 'story', 'other')),
  -- Who chose the boundaries: the model id (e.g. claude-opus-5-5) or 'rules' for the fallback picker.
  add column picked_by text;

comment on column public.moments.kind is 'Moment type from find.moments; the hook writer conditions on it.';
