// Workstream 4 "done when": a test brand funds a campaign (Stripe test-mode flow, with a fake gateway and a
// signed webhook) and approves briefs; plus edits, launch/pause, org isolation and the results roll-up.
// Needs a migrated DATABASE_URL (pnpm db:test-reset). Enabled with E2E=1, like the foundation's e2e test.
import Stripe from "stripe";
import { afterAll, beforeAll, describe, expect, it } from "vitest";
import { getPool } from "@clipping/db";
import type { SessionUser } from "@/lib/auth";
import { decideBriefs, editBrief, listBriefs } from "@/lib/brand/briefs";
import { parseCampaignForm } from "@/lib/brand/campaign-form";
import { changeCampaignStatus, createCampaign, getBrandContext, getCampaign, listCampaigns, requestBriefs, saveBrandProfile, updateCampaign } from "@/lib/brand/campaigns";
import { confirmCheckoutReturn, fulfillCheckoutSession, handleStripeEvent, parseWebhook, startCheckout, type CheckoutSessionLike, type PaymentGateway } from "@/lib/brand/payments";
import { getCampaignResults } from "@/lib/brand/results";

const d = process.env.E2E ? describe : describe.skip;
const db = () => getPool();

async function signUp(role: "brand" | "creator", name: string): Promise<SessionUser> {
  const email = `${role}-${crypto.randomUUID()}@test.local`;
  const { rows } = await db().query<{ id: string }>("insert into auth.users (email, raw_user_meta_data) values ($1, $2) returning id", [email, JSON.stringify({ role, org_name: name, display_name: name })]);
  const id = rows[0]!.id;
  const orgs = await db().query<{ org_id: string }>("select org_id from memberships where user_id = $1", [id]);
  const creator = await db().query<{ id: string }>("select id from creators where user_id = $1", [id]);
  return { id, email, role, displayName: name, orgIds: orgs.rows.map((r) => r.org_id), creatorId: creator.rows[0]?.id ?? null };
}

/** A fake Stripe: remembers sessions, lets the test mark them paid. */
class FakeGateway implements PaymentGateway {
  sessions = new Map<string, CheckoutSessionLike>();
  created: Parameters<PaymentGateway["createCheckoutSession"]>[0][] = [];
  async createCheckoutSession(p: Parameters<PaymentGateway["createCheckoutSession"]>[0]) {
    this.created.push(p);
    const s: CheckoutSessionLike = { id: `cs_test_${crypto.randomUUID().replace(/-/g, "")}`, url: "https://checkout.stripe.test/pay", status: "open", payment_status: "unpaid", amount_total: p.amount_cents, currency: p.currency.toLowerCase(), metadata: p.metadata };
    this.sessions.set(s.id, s);
    return s;
  }
  async retrieveCheckoutSession(id: string) {
    const s = this.sessions.get(id);
    if (!s) throw new Error("no such session");
    return s;
  }
  pay(id: string) {
    const s = this.sessions.get(id)!;
    Object.assign(s, { status: "complete", payment_status: "paid", payment_intent: `pi_${id.slice(8)}` });
    return s;
  }
}

/** Seed what workstreams 2 and 3 would write: a processed video, a moment, and `n` draft briefs. */
async function seedBriefs(orgId: string, campaignId: string, n: number) {
  const sv = await db().query<{ id: string }>(
    "insert into source_videos (org_id, campaign_id, r2_key, status, duration_s) values ($1, $2, $3, 'ready', 600) returning id",
    [orgId, campaignId, `orgs/${orgId}/source/${crypto.randomUUID()}/demo.mp4`],
  );
  const svId = sv.rows[0]!.id;
  const m = await db().query<{ id: string }>("insert into moments (org_id, source_video_id, start_s, end_s, reason) values ($1, $2, 12, 27.5, 'demo') returning id", [orgId, svId]);
  const ids: string[] = [];
  const hookTypes = ["curiosity", "pov", "problem"];
  for (let i = 0; i < n; i++) {
    const hookType = hookTypes[i % hookTypes.length]!;
    const h = await db().query<{ id: string }>("insert into hooks (org_id, moment_id, text, hook_type) values ($1, $2, $3, $4) returning id", [orgId, m.rows[0]!.id, `Hook ${i}`, hookType]);
    const v = await db().query<{ id: string }>(
      "insert into variants (org_id, campaign_id, moment_id, hook_id, format, length_s, status) values ($1, $2, $3, $4, 'talking_head_screen', 20, 'selected') returning id",
      [orgId, campaignId, m.rows[0]!.id, h.rows[0]!.id],
    );
    const p = await db().query<{ id: string }>("insert into predictions (org_id, variant_id, model_version, predicted_lift, uncertainty, band) values ($1, $2, 'rules-v0', $3, 0.5, 'medium') returning id", [orgId, v.rows[0]!.id, 1 - i / 10]);
    const content = { hook_line: `Hook ${i}`, hook_type: hookType, format: "talking_head_screen", shots: [{ description: "Face to camera" }], source_clip: { source_video_id: svId, start_s: 12, end_s: 27.5 }, cta: "Link in bio", disclosure: "#ad" };
    const b = await db().query<{ id: string }>(
      "insert into briefs (org_id, campaign_id, variant_id, prediction_id, content, predicted_band) values ($1, $2, $3, $4, $5, 'medium') returning id",
      [orgId, campaignId, v.rows[0]!.id, p.rows[0]!.id, JSON.stringify(content)],
    );
    ids.push(b.rows[0]!.id);
  }
  return { svId, briefIds: ids };
}

const form = { name: "Finals week push", budget: "500", cpm: "2", install_bonus: "1.50", platforms: ["tiktok", "instagram"], destination_url: "https://studyly.test" };

d("brand dashboard (workstream 4)", () => {
  let brand: SessionUser;
  let other: SessionUser;
  let campaignId: string;
  let orgId: string;
  const gw = new FakeGateway();

  beforeAll(async () => {
    brand = await signUp("brand", "Studyly");
    other = await signUp("brand", "Rival");
    process.env.STRIPE_WEBHOOK_SECRET = "whsec_test_brand_dashboard";
  });
  afterAll(async () => {
    await getPool().end();
  });

  it("onboards the brand, then creates and edits a draft campaign", async () => {
    expect((await getBrandContext(brand))?.brand).toBeNull();
    await expect(createCampaign(brand, parseCampaignForm(form, { hasAppIds: false }))).rejects.toThrow(/brand profile/);
    const b = await saveBrandProfile(brand, { name: "Studyly", website_url: "https://studyly.test", app_category: "study", ios_app_id: "1234567890", android_package: null });
    expect((await getBrandContext(brand))?.brand?.id).toBe(b.id);
    orgId = (await getBrandContext(brand))!.orgId;

    campaignId = await createCampaign(brand, parseCampaignForm(form, { hasAppIds: true }));
    const c = await getCampaign(orgId, campaignId);
    expect(c).toMatchObject({ status: "draft", budget_cents: "50000", cpm_cents: 200, install_bonus_cents: 150, platforms: ["tiktok", "instagram"] });

    await updateCampaign(brand, campaignId, parseCampaignForm({ ...form, budget: "1000" }, { hasAppIds: true }));
    expect((await getCampaign(orgId, campaignId)).budget_cents).toBe("100000");
    expect((await listCampaigns(orgId)).map((x) => x.id)).toEqual([campaignId]);
  });

  it("keeps other brands out", async () => {
    await saveBrandProfile(other, { name: "Rival", website_url: null, app_category: null, ios_app_id: null, android_package: null });
    const otherOrg = (await getBrandContext(other))!.orgId;
    await expect(getCampaign(otherOrg, campaignId)).rejects.toThrow(/not found/);
    await expect(updateCampaign(other, campaignId, parseCampaignForm(form, { hasAppIds: true }))).rejects.toThrow(/not found/);
    await expect(startCheckout(other, campaignId, gw)).rejects.toThrow(/not found/);
    await expect(changeCampaignStatus(other, campaignId, "cancel")).rejects.toThrow(/not found/);
    expect(await listCampaigns(otherOrg)).toEqual([]);
  });

  it("funds the campaign through Checkout and a signed webhook, idempotently", async () => {
    const first = await startCheckout(brand, campaignId, gw);
    expect(first.url).toBe("https://checkout.stripe.test/pay");
    expect(gw.created[0]).toMatchObject({ amount_cents: 100000, currency: "USD", metadata: { campaign_id: campaignId, org_id: orgId } });
    // Clicking again reuses the open session instead of creating a second invoice.
    expect((await startCheckout(brand, campaignId, gw)).invoice_id).toBe(first.invoice_id);
    expect(gw.created).toHaveLength(1);
    // Terms are locked while a payment is in flight.
    await expect(updateCampaign(brand, campaignId, parseCampaignForm(form, { hasAppIds: true }))).rejects.toThrow(/in progress/);

    const [sessionId] = [...gw.sessions.keys()];
    // A tampered amount does not fund anything.
    expect(await fulfillCheckoutSession({ ...gw.sessions.get(sessionId!)!, payment_status: "paid", amount_total: 100 })).toBe("amount_mismatch");
    // Unpaid is not funded.
    expect(await confirmCheckoutReturn(brand, campaignId, sessionId!, gw)).toBe("not_paid");

    const paid = gw.pay(sessionId!);
    const payload = JSON.stringify({ id: "evt_test_1", object: "event", type: "checkout.session.completed", data: { object: paid } });
    const header = Stripe.webhooks.generateTestHeaderString({ payload, secret: process.env.STRIPE_WEBHOOK_SECRET! });
    expect(() => parseWebhook(payload, "t=1,v1=bad")).toThrow(/bad signature/);
    expect(await handleStripeEvent(parseWebhook(payload, header))).toBe("funded");
    // Webhook retry and the success-URL return are both no-ops now.
    expect(await handleStripeEvent(parseWebhook(payload, header))).toBe("already_paid");
    expect(await confirmCheckoutReturn(brand, campaignId, sessionId!, gw)).toBe("already_paid");

    expect((await getCampaign(orgId, campaignId)).status).toBe("funded");
    const inv = await db().query("select status, amount_cents, stripe_payment_intent_id from invoices where campaign_id = $1 and status = 'paid'", [campaignId]);
    expect(inv.rows).toEqual([{ status: "paid", amount_cents: "100000", stripe_payment_intent_id: expect.stringMatching(/^pi_/) }]);
    await expect(updateCampaign(brand, campaignId, parseCampaignForm(form, { hasAppIds: true }))).rejects.toThrow(/funded campaign cannot be edited/);
    await expect(startCheckout(brand, campaignId, gw)).rejects.toThrow(/already funded/);
  });

  it("reviews briefs: approve, reject, edit, and launch publishes approved ones", async () => {
    const { svId, briefIds } = await seedBriefs(orgId, campaignId, 4);
    const [a, b, c, e] = briefIds as [string, string, string, string];
    expect((await listBriefs(orgId, campaignId)).map((x) => x.status)).toEqual(["draft", "draft", "draft", "draft"]);

    expect(await decideBriefs(brand, campaignId, [a, b], "approve")).toBe(2);
    expect(await decideBriefs(brand, campaignId, [c], "reject")).toBe(1);
    expect(await decideBriefs(other, campaignId, [e], "approve").catch((x: Error) => x.message)).toMatch(/not found/);

    await editBrief(brand, campaignId, e, { hook_line: "POV: 2am before the exam", shots: "Face to camera (3s)", cta: "Try it free", disclosure: "Paid partnership" });
    const edited = (await listBriefs(orgId, campaignId)).find((x) => x.id === e)!;
    expect(edited.content).toMatchObject({ hook_line: "POV: 2am before the exam", hook_type: "curiosity", cta: "Try it free" });

    await changeCampaignStatus(brand, campaignId, "launch");
    const statuses = Object.fromEntries((await listBriefs(orgId, campaignId)).map((x) => [x.id, x.status]));
    expect(statuses).toEqual({ [a]: "open", [b]: "open", [c]: "rejected", [e]: "draft" });
    // On a live campaign, approving publishes straight away.
    expect(await decideBriefs(brand, campaignId, [e], "approve")).toBe(1);
    expect((await listBriefs(orgId, campaignId)).find((x) => x.id === e)!.status).toBe("open");

    await changeCampaignStatus(brand, campaignId, "pause");
    expect((await listBriefs(orgId, campaignId)).filter((x) => x.status === "open")).toHaveLength(0);
    await changeCampaignStatus(brand, campaignId, "resume");
    expect((await listBriefs(orgId, campaignId)).filter((x) => x.status === "open")).toHaveLength(3);
    await expect(changeCampaignStatus(brand, campaignId, "launch")).rejects.toThrow(/cannot launch a active/);

    const jobId = await requestBriefs(brand, campaignId, svId);
    expect(await requestBriefs(brand, campaignId, svId)).toBe(jobId);
    const audit = await db().query<{ action: string }>("select action from audit_log where org_id = $1", [orgId]);
    expect(audit.rows.map((r) => r.action)).toEqual(expect.arrayContaining(["campaign.funded", "brief.approved", "brief.rejected", "brief.edited", "campaign.launch"]));
  });

  it("rolls results up by post, creator and hook type", async () => {
    const creator = await signUp("creator", "Ana");
    const [brief] = (await listBriefs(orgId, campaignId)).filter((x) => x.status === "open");
    const asg = await db().query<{ id: string }>("insert into assignments (org_id, campaign_id, brief_id, creator_id, status) values ($1, $2, $3, $4, 'posted') returning id", [orgId, campaignId, brief!.id, creator.creatorId]);
    const post = await db().query<{ id: string }>("insert into posts (org_id, assignment_id, creator_id, platform, url, posted_at) values ($1, $2, $3, 'tiktok', 'https://tiktok.test/v/1', now()) returning id", [orgId, asg.rows[0]!.id, creator.creatorId]);
    const postId = post.rows[0]!.id;
    for (const [h, views, mins] of [["1h", 800, 60], ["6h", 4000, 360], ["24h", 12000, 1440]] as const)
      await db().query("insert into metric_snapshots (org_id, post_id, horizon, views, captured_at) values ($1, $2, $3, $4, now() + make_interval(mins => $5))", [orgId, postId, h, views, mins]);
    for (const [type, n] of [["install", 6], ["click", 40]] as const)
      for (let i = 0; i < n; i++)
        await db().query("insert into conversion_events (org_id, campaign_id, event_type, source, post_id, occurred_at) values ($1, $2, $3, 'manual', $4, now())", [orgId, campaignId, type, postId]);
    await db().query("insert into conversion_events (org_id, campaign_id, event_type, source, assignment_id, occurred_at) values ($1, $2, 'install', 'promo_code', $3, now())", [orgId, campaignId, asg.rows[0]!.id]);
    await db().query("insert into conversion_events (org_id, campaign_id, event_type, source, occurred_at) values ($1, $2, 'install', 'appsflyer', now())", [orgId, campaignId]);
    await db().query("insert into payout_ledger (org_id, campaign_id, creator_id, post_id, entry_type, amount_cents) values ($1, $2, $3, $4, 'earned', 3450)", [orgId, campaignId, creator.creatorId, postId]);

    const r = await getCampaignResults(orgId, campaignId);
    expect(r.posts).toHaveLength(1);
    expect(r.posts[0]).toMatchObject({ post_id: postId, views: 12000, clicks: 40, installs: 7, earned_cents: 3450, creator_name: "Ana", hook_type: brief!.content.hook_type });
    expect(r.curves[postId]!.map((p) => p.views)).toEqual([800, 4000, 12000]);
    expect(r.unattributed).toEqual({ clicks: 0, installs: 1, trials: 0 });
    expect(r.funded_cents).toBe(100000);
    expect(r.earned_cents).toBe(3450);

    // Another brand sees none of it.
    const otherOrg = (await getBrandContext(other))!.orgId;
    expect((await getCampaignResults(otherOrg, campaignId)).posts).toEqual([]);
  });
});
