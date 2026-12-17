-- Workstream 3 (render step): finished vertical videos rendered from a brief and its source clip.
--
--   brief --render.brief--> renders row (one per brief) -> R2 orgs/{org}/renders/{brief_id}/...
--
-- A render is what can be made from the brand's own footage: the clip cut and reframed, the hook burned in at
-- the open, captions from the transcript, the brief's on-screen text and the opening where the footage allows
-- it. Anything only a creator can film (their face, a reaction split, a skit) is listed in creator_todo and is
-- never faked, so ready_to_post is true only when nothing is left to film. Additive only.

create type public.render_status as enum ('rendering', 'ready', 'failed');

create table public.renders (
  id uuid primary key default gen_random_uuid(),
  org_id uuid not null,
  brief_id uuid not null,
  status public.render_status not null default 'rendering',
  renderer_version text not null,
  -- Visual look (media/render/looks.py); briefs of one batch get different looks.
  look text not null,
  video_r2_key text,
  cover_r2_key text,
  duration_s numeric(8, 3) check (duration_s is null or duration_s > 0),
  bytes bigint check (bytes is null or bytes > 0),
  -- True when the video can be posted as is; false when creator_todo lists shots still to film.
  ready_to_post boolean not null default false,
  -- [{ "kind": "film_first_shot" | "film_format" | "voiceover" | "tracking" | "disclosure", "text": "..." }]
  creator_todo jsonb not null default '[]'::jsonb,
  -- What was rendered: segments, overlays with timings, caption source (real or estimated word timings).
  plan jsonb not null default '{}'::jsonb,
  error text,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  unique (id, org_id),
  unique (brief_id),
  foreign key (brief_id, org_id) references public.briefs (id, org_id) on delete cascade
);
create index renders_org_idx on public.renders (org_id, status);

create trigger renders_updated_at before update on public.renders for each row execute function public.set_updated_at();

alter table public.renders enable row level security;
revoke all on public.renders from anon;

create policy renders_member_read on public.renders for select to authenticated
  using (org_id is not null and public.is_org_member(org_id));
create policy renders_admin_read on public.renders for select to authenticated
  using (public.is_admin());
-- Creators see the render of a brief they can see (open, or assigned to them), mirroring briefs_creator_read.
create policy renders_creator_read on public.renders for select to authenticated
  using (
    exists (
      select 1 from public.briefs b
      where b.id = renders.brief_id
        and ((b.status = 'open' and public.current_creator_id() is not null)
             or exists (select 1 from public.assignments a
                        where a.brief_id = b.id and a.creator_id = public.current_creator_id()))
    )
  );

comment on table public.renders is 'Finished vertical video per brief, rendered from the source clip (render.brief job).';
