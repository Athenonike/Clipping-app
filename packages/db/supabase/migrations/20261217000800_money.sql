-- Money: append-only payout ledger and brand invoices.
-- Balances are always computed from the ledger, never stored. Ledger rows are never deleted,
-- not even by cascade: every foreign key into the ledger is ON DELETE RESTRICT.

create type public.invoice_status as enum ('draft', 'open', 'paid', 'void', 'refunded');

create table public.payout_ledger (
  id bigint generated always as identity primary key,
  -- The brand org whose campaign the money belongs to.
  org_id uuid not null references public.orgs (id) on delete restrict,
  campaign_id uuid not null references public.campaigns (id) on delete restrict,
  creator_id uuid references public.creators (id) on delete restrict,
  post_id uuid references public.posts (id) on delete restrict,
  entry_type public.ledger_entry_type not null,
  -- Signed: positive adds to what the creator is owed, negative takes away (paid, reversed).
  amount_cents bigint not null,
  currency char(3) not null default 'USD',
  related_entry_id bigint references public.payout_ledger (id) on delete restrict,
  stripe_transfer_id text,
  memo text,
  created_by uuid references auth.users (id) on delete set null,
  created_at timestamptz not null default now(),
  check (entry_type = 'fee' or creator_id is not null)
);
create index payout_ledger_creator_idx on public.payout_ledger (creator_id, created_at);
create index payout_ledger_campaign_idx on public.payout_ledger (campaign_id);

create trigger payout_ledger_append_only before update or delete on public.payout_ledger for each row execute function public.forbid_mutation();

create table public.invoices (
  id uuid primary key default gen_random_uuid(),
  org_id uuid not null,
  campaign_id uuid not null,
  stripe_checkout_session_id text unique,
  stripe_payment_intent_id text unique,
  amount_cents bigint not null check (amount_cents >= 0),
  currency char(3) not null default 'USD',
  status public.invoice_status not null default 'draft',
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  paid_at timestamptz,
  foreign key (campaign_id, org_id) references public.campaigns (id, org_id) on delete restrict
);

create trigger invoices_updated_at before update on public.invoices for each row execute function public.set_updated_at();

-- Per creator and currency: earned/held/released/paid totals straight from the ledger.
create view public.creator_balances
with (security_invoker = true)
as
select
  creator_id,
  currency,
  sum(amount_cents) filter (where entry_type = 'earned') as earned_cents,
  sum(amount_cents) filter (where entry_type = 'held') as held_cents,
  sum(amount_cents) filter (where entry_type = 'released') as released_cents,
  sum(amount_cents) filter (where entry_type = 'paid') as paid_cents,
  sum(amount_cents) filter (where entry_type = 'reversed') as reversed_cents
from public.payout_ledger
where creator_id is not null
group by creator_id, currency;
