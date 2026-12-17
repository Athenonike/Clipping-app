import "server-only";
import Stripe from "stripe";
import { getPool } from "../db";
import type { SessionUser } from "../auth";
import { HttpError } from "../errors";
import { audit, getCampaign, requireBrandContext, withTx } from "./campaigns";

// Funding a campaign: Stripe Checkout in payment mode for the campaign budget. The brand is sent to Stripe,
// and the campaign becomes "funded" when Stripe reports the session paid, by webhook or when the brand lands
// back on the success URL (whichever comes first; fulfilment is idempotent).

/** The slice of a Checkout Session we use. Matches Stripe's object shape. */
export type CheckoutSessionLike = {
  id: string;
  url?: string | null;
  status?: string | null;
  payment_status: string;
  amount_total: number | null;
  currency: string | null;
  payment_intent?: string | { id: string } | null;
  metadata?: Record<string, string> | null;
};

/** The few Stripe calls we make, so tests can pass a fake. */
export interface PaymentGateway {
  createCheckoutSession(params: {
    amount_cents: number;
    currency: string;
    product_name: string;
    customer_email: string | null;
    success_url: string;
    cancel_url: string;
    metadata: Record<string, string>;
    idempotency_key: string;
  }): Promise<CheckoutSessionLike>;
  retrieveCheckoutSession(id: string): Promise<CheckoutSessionLike>;
}

let stripeClient: Stripe | undefined;
function stripe(): Stripe {
  const key = process.env.STRIPE_SECRET_KEY;
  if (!key) throw new HttpError(503, "payments are not configured (STRIPE_SECRET_KEY)");
  stripeClient ??= new Stripe(key);
  return stripeClient;
}

export const stripeGateway: PaymentGateway = {
  async createCheckoutSession(p) {
    const s = await stripe().checkout.sessions.create(
      {
        mode: "payment",
        line_items: [{ quantity: 1, price_data: { currency: p.currency.toLowerCase(), unit_amount: p.amount_cents, product_data: { name: p.product_name } } }],
        customer_email: p.customer_email ?? undefined,
        success_url: p.success_url,
        cancel_url: p.cancel_url,
        metadata: p.metadata,
        payment_intent_data: { metadata: p.metadata },
      },
      { idempotencyKey: p.idempotency_key },
    );
    return s as unknown as CheckoutSessionLike;
  },
  async retrieveCheckoutSession(id) {
    return (await stripe().checkout.sessions.retrieve(id)) as unknown as CheckoutSessionLike;
  },
};

/**
 * Local development without Stripe keys: PAYMENTS_DEV_BYPASS=1 marks the payment paid at once.
 * Never active in production builds.
 */
export const devBypassEnabled = () =>
  process.env.NODE_ENV !== "production" && process.env.PAYMENTS_DEV_BYPASS === "1" && !process.env.STRIPE_SECRET_KEY;

const appUrl = () => (process.env.NEXT_PUBLIC_APP_URL || "http://localhost:3000").replace(/\/$/, "");

/** Start funding a draft campaign. Returns the URL to send the brand to. */
export async function startCheckout(user: SessionUser, campaignId: string, gateway: PaymentGateway = stripeGateway): Promise<{ url: string; invoice_id: string }> {
  const ctx = await requireBrandContext(user);
  const c = await getCampaign(ctx.orgId, campaignId);
  if (c.status !== "draft") throw new HttpError(409, `a ${c.status} campaign is already funded or closed`);
  const amount = Number(c.budget_cents);
  if (!(amount > 0)) throw new HttpError(409, "set a budget first");

  const pool = getPool();
  // Reuse an open invoice for the same amount (double clicks, back button); void stale ones.
  const { rows: open } = await pool.query<{ id: string; amount_cents: string; stripe_checkout_session_id: string | null }>(
    "select id, amount_cents, stripe_checkout_session_id from public.invoices where campaign_id = $1 and org_id = $2 and status = 'open'",
    [campaignId, ctx.orgId],
  );
  for (const inv of open) {
    if (Number(inv.amount_cents) === amount && inv.stripe_checkout_session_id && !devBypassEnabled()) {
      const s = await gateway.retrieveCheckoutSession(inv.stripe_checkout_session_id);
      if (s.status === "open" && s.url) return { url: s.url, invoice_id: inv.id };
      if (s.payment_status === "paid") {
        await fulfillCheckoutSession(s);
        return { url: `${appUrl()}/brand/campaigns/${campaignId}?funded=1`, invoice_id: inv.id };
      }
    }
    await pool.query("update public.invoices set status = 'void' where id = $1 and status = 'open'", [inv.id]);
  }

  const { rows } = await pool.query<{ id: string }>(
    "insert into public.invoices (org_id, campaign_id, amount_cents, currency, status) values ($1, $2, $3, $4, 'open') returning id",
    [ctx.orgId, campaignId, amount, c.currency],
  );
  const invoiceId = rows[0]!.id;
  const metadata = { campaign_id: campaignId, invoice_id: invoiceId, org_id: ctx.orgId };

  if (devBypassEnabled()) {
    await fulfillCheckoutSession({ id: `dev_${invoiceId}`, payment_status: "paid", amount_total: amount, currency: c.currency.toLowerCase(), metadata });
    return { url: `${appUrl()}/brand/campaigns/${campaignId}?funded=1`, invoice_id: invoiceId };
  }

  const session = await gateway.createCheckoutSession({
    amount_cents: amount,
    currency: c.currency,
    product_name: `Campaign budget: ${c.name}`,
    customer_email: user.email,
    success_url: `${appUrl()}/brand/campaigns/${campaignId}?checkout_session={CHECKOUT_SESSION_ID}`,
    cancel_url: `${appUrl()}/brand/campaigns/${campaignId}?checkout=cancelled`,
    metadata,
    idempotency_key: `invoice:${invoiceId}`,
  });
  await pool.query("update public.invoices set stripe_checkout_session_id = $1 where id = $2", [session.id, invoiceId]);
  await audit(pool, user, ctx.orgId, "campaign.checkout_started", "campaign", campaignId, { invoice_id: invoiceId, amount_cents: amount });
  if (!session.url) throw new HttpError(502, "Stripe returned no checkout URL");
  return { url: session.url, invoice_id: invoiceId };
}

export type FulfillResult = "funded" | "already_paid" | "not_paid" | "unknown_invoice" | "amount_mismatch";

/**
 * Record a paid Checkout Session: invoice → paid, campaign draft → funded. Safe to call any number of times
 * for the same session. The invoice is found by metadata.invoice_id and must match the session id (once set),
 * the org, the amount and the currency, so a forged or replayed session cannot fund another campaign.
 */
export async function fulfillCheckoutSession(s: CheckoutSessionLike): Promise<FulfillResult> {
  if (s.payment_status !== "paid" && s.payment_status !== "no_payment_required") return "not_paid";
  const invoiceId = s.metadata?.invoice_id;
  if (!invoiceId || !/^[0-9a-f-]{36}$/i.test(invoiceId)) return "unknown_invoice";
  const paymentIntent = typeof s.payment_intent === "string" ? s.payment_intent : (s.payment_intent?.id ?? null);

  return withTx(async (db) => {
    const { rows } = await db.query<{ id: string; org_id: string; campaign_id: string; amount_cents: string; currency: string; status: string; stripe_checkout_session_id: string | null }>(
      "select id, org_id, campaign_id, amount_cents, currency, status, stripe_checkout_session_id from public.invoices where id = $1 for update",
      [invoiceId],
    );
    const inv = rows[0];
    if (!inv || inv.org_id !== s.metadata?.org_id || inv.campaign_id !== s.metadata?.campaign_id) return "unknown_invoice";
    if (inv.stripe_checkout_session_id && inv.stripe_checkout_session_id !== s.id) return "unknown_invoice";
    if (inv.status === "paid") return "already_paid";
    if (Number(inv.amount_cents) !== s.amount_total || inv.currency.toLowerCase() !== (s.currency ?? "").toLowerCase()) {
      await db.query(
        "insert into public.audit_log (org_id, action, subject_type, subject_id, data) values ($1, 'invoice.amount_mismatch', 'invoice', $2, $3)",
        [inv.org_id, inv.id, JSON.stringify({ session: s.id, amount_total: s.amount_total, currency: s.currency })],
      );
      return "amount_mismatch";
    }
    await db.query(
      `update public.invoices set status = 'paid', paid_at = now(), stripe_checkout_session_id = $2,
              stripe_payment_intent_id = coalesce($3, stripe_payment_intent_id) where id = $1`,
      [inv.id, s.id, paymentIntent],
    );
    const funded = await db.query(
      "update public.campaigns set status = 'funded' where id = $1 and org_id = $2 and status = 'draft' and budget_cents = $3",
      [inv.campaign_id, inv.org_id, inv.amount_cents],
    );
    await db.query(
      "insert into public.audit_log (org_id, action, subject_type, subject_id, data) values ($1, 'campaign.funded', 'campaign', $2, $3)",
      [inv.org_id, inv.campaign_id, JSON.stringify({ invoice_id: inv.id, session: s.id, amount_cents: Number(inv.amount_cents), status_changed: (funded.rowCount ?? 0) > 0 })],
    );
    return "funded";
  });
}

/** An expired or abandoned session voids its invoice so the brand can start again. */
export async function voidCheckoutSession(s: CheckoutSessionLike): Promise<void> {
  await getPool().query("update public.invoices set status = 'void' where stripe_checkout_session_id = $1 and status = 'open'", [s.id]);
}

/** The success URL lands here: confirm with Stripe rather than trusting the query string. */
export async function confirmCheckoutReturn(user: SessionUser, campaignId: string, sessionId: string, gateway: PaymentGateway = stripeGateway): Promise<FulfillResult> {
  const ctx = await requireBrandContext(user);
  await getCampaign(ctx.orgId, campaignId);
  if (!/^cs_[A-Za-z0-9_]+$/.test(sessionId)) return "unknown_invoice";
  const s = await gateway.retrieveCheckoutSession(sessionId);
  if (s.metadata?.campaign_id !== campaignId || s.metadata?.org_id !== ctx.orgId) return "unknown_invoice";
  return fulfillCheckoutSession(s);
}

/** Verify and parse a webhook delivery. Throws HttpError(400) on a bad signature. */
export function parseWebhook(rawBody: string, signature: string | null): { type: string; data: { object: unknown } } {
  const secret = process.env.STRIPE_WEBHOOK_SECRET;
  if (!secret) throw new HttpError(503, "STRIPE_WEBHOOK_SECRET is not set");
  if (!signature) throw new HttpError(400, "missing stripe-signature");
  try {
    return Stripe.webhooks.constructEvent(rawBody, signature, secret) as unknown as { type: string; data: { object: unknown } };
  } catch {
    throw new HttpError(400, "bad signature");
  }
}

export async function handleStripeEvent(event: { type: string; data: { object: unknown } }): Promise<string> {
  const s = event.data.object as CheckoutSessionLike;
  switch (event.type) {
    case "checkout.session.completed":
    case "checkout.session.async_payment_succeeded":
      return fulfillCheckoutSession(s);
    case "checkout.session.expired":
    case "checkout.session.async_payment_failed":
      await voidCheckoutSession(s);
      return "voided";
    default:
      return "ignored";
  }
}
