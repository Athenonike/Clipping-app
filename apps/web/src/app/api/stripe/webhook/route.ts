import { errorResponse } from "@/lib/auth";
import { handleStripeEvent, parseWebhook } from "@/lib/brand/payments";

/** Stripe webhook endpoint. Point a Stripe webhook (or `stripe listen --forward-to`) at /api/stripe/webhook. */
export async function POST(request: Request) {
  try {
    const event = parseWebhook(await request.text(), request.headers.get("stripe-signature"));
    const outcome = await handleStripeEvent(event);
    return Response.json({ received: true, outcome });
  } catch (err) {
    return errorResponse(err);
  }
}
