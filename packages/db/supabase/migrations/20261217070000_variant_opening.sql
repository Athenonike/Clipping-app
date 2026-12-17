-- Workstream 3 (brief engine): the opening of each variant and the hook writer's concrete first shot.
-- Two briefs must differ in source moment, opening or edit format, never only in hook and caption text, so
-- the opening is stored per variant and is part of the selector's distinctness key. Additive only.
alter table public.variants
  add column opening text
    check (opening is null or opening in
      ('face_cam', 'result_first', 'screen_first', 'text_card', 'reaction_cold_open', 'in_scene', 'motion_hook'));

alter table public.hooks
  add column first_shot text;

comment on column public.variants.opening is 'What the viewer sees in the first 1-2 seconds (generation/taxonomy.py OPENINGS).';
comment on column public.hooks.first_shot is 'The hook writer''s concrete first shot for this hook.';
