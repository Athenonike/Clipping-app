// Creator portal (workstream 5) against a migrated database. Runs when DATABASE_URL is set
// (pnpm db:test-reset first). Cut uploads also need S3 and run with E2E=1, like e2e.test.ts.
import { CreateBucketCommand } from "@aws-sdk/client-s3";
import { afterAll, beforeAll, describe, expect, it, vi } from "vitest";
import { getPool } from "@clipping/db";
import type { BriefContent } from "@clipping/contracts";
import type { SessionUser } from "@/lib/auth";
import { decryptToken } from "@/lib/crypto";
import { acceptBrief, listMarketplace, withdrawAssignment } from "@/lib/creator/marketplace";
import { mockProvider } from "@/lib/creator/oauth";
import { approvePost, getAssignment, submitPostUrl } from "@/lib/creator/posting";
import { connectAccount, disconnectAccount, getAccessToken } from "@/lib/creator/social-accounts";
import { completeCutUpload, createCutUpload } from "@/lib/creator/submissions";
import { overrideVetting } from "@/lib/creator/vetting";
import { getEarnings } from "@/lib/creator/earnings";
import { bucket, r2 } from "@/lib/storage";

const d = process.env.DATABASE_URL ? describe : describe.skip;
const e2e = process.env.E2E ? it : it.skip;
process.env.TOKEN_ENCRYPTION_KEY ??= Buffer.alloc(32, 7).toString("base64");

const pool = () => getPool();
const uid = () => crypto.randomUUID().replace(/-/g, "").slice(0, 10);

async function signUp(role: "creator" | "brand" | "admin", meta: Record<string, unknown> = {}): Promise<SessionUser> {
  const email = `${role}-${crypto.randomUUID()}@test.local`;
  const { rows } = await pool().query<{ id: string }>("insert into auth.users (email, raw_user_meta_data) values ($1, $2) returning id", [
    email, JSON.stringify({ role: role === "admin" ? "creator" : role, ...meta }),
  ]);
  const id = rows[0]!.id;
  // Admins are promoted by SQL in real life; the lib only trusts SessionUser.role, so the test sets it there.
  const orgs = await pool().query<{ org_id: string }>("select org_id from memberships where user_id = $1", [id]);
  const c = await pool().query<{ id: string }>("select id from creators where user_id = $1", [id]);
  return { id, email, role, displayName: role, orgIds: orgs.rows.map((r) => r.org_id), creatorId: role === "creator" ? c.rows[0]!.id : null };
}

/** Connect through the mock provider and record a vetting result, as the compute.vetting job would. */
async function connected(user: SessionUser, platform: "tiktok" | "instagram" | "youtube", handle: string, tier = "b") {
  const { socialAccountId, jobId } = await connectAccount(user, platform, handle, "http://x/cb", mockProvider(platform));
  await pool().query(
    "insert into account_vetting (org_id, social_account_id, tier, bot_risk, computed_by) select org_id, id, $2, 0.05, 'job' from social_accounts where id = $1",
    [socialAccountId, tier],
  );
  await pool().query("select refresh_creator_tier($1)", [user.creatorId]);
  return { socialAccountId, jobId };
}

async function campaign(brandOrg: string, opts: { platforms?: string[]; audience?: object; cap?: number | null } = {}) {
  const b = await pool().query<{ id: string }>("insert into brands (org_id, name) values ($1, 'Acme Apps') returning id", [brandOrg]);
  const c = await pool().query<{ id: string }>(
    `insert into campaigns (org_id, brand_id, name, status, cpm_cents, install_bonus_cents, cap_per_post_cents, platforms, target_audience)
     values ($1, $2, 'Launch', 'active', 300, 150, $3, $4, $5) returning id`,
    [brandOrg, b.rows[0]!.id, opts.cap ?? null, opts.platforms ?? ["tiktok", "instagram", "youtube"], JSON.stringify(opts.audience ?? {})],
  );
  return c.rows[0]!.id;
}

async function brief(orgId: string, campaignId: string, format: BriefContent["format"] = "green_screen") {
  const q = <T extends Record<string, unknown>>(sql: string, v: unknown[]) => pool().query<T>(sql, v).then((r) => r.rows[0]!);
  const sv = await q<{ id: string }>("insert into source_videos (org_id, campaign_id, r2_key, status) values ($1, $2, $3, 'ready') returning id", [orgId, campaignId, `orgs/${orgId}/source/${crypto.randomUUID()}/a.mp4`]);
  const m = await q<{ id: string }>("insert into moments (org_id, source_video_id, start_s, end_s) values ($1, $2, 1, 8) returning id", [orgId, sv.id]);
  const h = await q<{ id: string }>("insert into hooks (org_id, moment_id, text, hook_type) values ($1, $2, 'POV: you', 'pov') returning id", [orgId, m.id]);
  const v = await q<{ id: string }>("insert into variants (org_id, campaign_id, moment_id, hook_id, format, length_s, status) values ($1, $2, $3, $4, $5, 20, 'selected') returning id", [orgId, campaignId, m.id, h.id, format]);
  const content: BriefContent = { hook_line: `POV ${crypto.randomUUID().slice(0, 6)}`, hook_type: "pov", format, shots: [{ description: "Face to camera" }], source_clip: { source_video_id: sv.id, start_s: 1, end_s: 8 }, caption: "this app fixed my mornings", cta: "Link in bio", disclosure: "#ad" };
  return (await q<{ id: string }>("insert into briefs (org_id, campaign_id, variant_id, status, content) values ($1, $2, $3, 'open', $4) returning id", [orgId, campaignId, v.id, JSON.stringify(content)])).id;
}

/** Workstream 6 stand-in: mark the latest cut approved. */
async function approveCut(assignmentId: string, orgId: string, creatorId: string) {
  await pool().query(
    "insert into submissions (org_id, assignment_id, creator_id, r2_key, status) values ($1, $2, $3, $4, 'approved')",
    [orgId, assignmentId, creatorId, `orgs/${orgId}/submissions/${crypto.randomUUID()}/cut.mp4`],
  );
  await pool().query("update assignments set status = 'approved' where id = $1", [assignmentId]);
}

d("creator portal", () => {
  let brand: SessionUser;
  beforeAll(async () => {
    brand = await signUp("brand", { org_name: "Acme" });
  });
  afterAll(async () => {
    await getPool().end();
  });

  it("connects an account with encrypted tokens and queues vetting", async () => {
    const maya = await signUp("creator");
    const h = `maya${uid()}`;
    const { socialAccountId, jobId } = await connectAccount(maya, "tiktok", h, "http://x/cb", mockProvider("tiktok"));
    const { rows } = await pool().query("select platform_account_id, handle, access_token_enc, refresh_token_enc, follower_count from social_accounts where id = $1", [socialAccountId]);
    expect(rows[0]).toMatchObject({ platform_account_id: `mock_tiktok_${h}`, handle: h });
    expect(decryptToken(rows[0].access_token_enc)).toBe(`mock-token:${h}`); // no AAD: the format the media pollers read
    expect(String(rows[0].access_token_enc)).not.toContain("mock-token");
    const job = await pool().query("select type, payload, status from jobs where id = $1", [jobId]);
    expect(job.rows[0]).toMatchObject({ type: "compute.vetting", status: "queued", payload: { social_account_id: socialAccountId } });

    // Reconnecting updates the same row; another creator can't claim it.
    const again = await connectAccount(maya, "tiktok", h, "http://x/cb", mockProvider("tiktok"));
    expect(again.socialAccountId).toBe(socialAccountId);
    const thief = await signUp("creator");
    await expect(connectAccount(thief, "tiktok", h, "http://x/cb", mockProvider("tiktok"))).rejects.toThrow(/another creator/);

    // Personal Instagram accounts are refused.
    await expect(connectAccount(maya, "instagram", `maya_personal${uid()}`, "http://x/cb", mockProvider("instagram"))).rejects.toThrow(/Creator or Business/);
  });

  it("refreshes a token that is about to expire", async () => {
    const c = await signUp("creator");
    const chan = `chan${uid()}`;
    const { socialAccountId } = await connectAccount(c, "youtube", chan, "http://x/cb", mockProvider("youtube"));
    await pool().query("update social_accounts set token_expires_at = now() + interval '1 minute' where id = $1", [socialAccountId]);
    const p = mockProvider("youtube");
    const refresh = vi.spyOn(p, "refresh");
    expect(await getAccessToken(socialAccountId, p)).toBe(`mock-token:${chan}`);
    expect(refresh).toHaveBeenCalledOnce();
    const { rows } = await pool().query<{ token_expires_at: Date }>("select token_expires_at from social_accounts where id = $1", [socialAccountId]);
    expect(rows[0]!.token_expires_at.getTime()).toBeGreaterThan(Date.now() + 30 * 60_000);
  });

  it("admin override sets the tier with a logged reason; disconnect drops it", async () => {
    const c = await signUp("creator");
    const admin = await signUp("admin");
    const { socialAccountId } = await connected(c, "tiktok", `t${Date.now()}`, "rejected");
    expect((await pool().query("select tier from creators where id = $1", [c.creatorId])).rows[0].tier).toBe("rejected");
    await expect(overrideVetting(admin, socialAccountId, "a", "no")).rejects.toThrow(/reason/);
    await expect(overrideVetting(c, socialAccountId, "a", "self-promotion")).rejects.toThrow(/admins only/);
    expect(await overrideVetting(admin, socialAccountId, "a", "Checked audience by hand")).toBe("a");
    const v = await pool().query("select computed_by, override_reason, decided_by from account_vetting where social_account_id = $1 order by created_at desc limit 1", [socialAccountId]);
    expect(v.rows[0]).toMatchObject({ computed_by: "admin", override_reason: "Checked audience by hand", decided_by: admin.id });

    await disconnectAccount(c, socialAccountId);
    const after = await pool().query("select s.revoked_at, s.access_token_enc, c.tier from social_accounts s join creators c on c.id = s.creator_id where s.id = $1", [socialAccountId]);
    expect(after.rows[0].revoked_at).not.toBeNull();
    expect(after.rows[0].access_token_enc).toBeNull();
    expect(after.rows[0].tier).toBe("unvetted");
  });

  it("marketplace: vetting, platform, min tier, one creator per brief, one format per campaign", async () => {
    const org = brand.orgIds[0]!;
    const camp = await campaign(org, { platforms: ["tiktok"], audience: { niches: ["fitness"] } });
    const b1 = await brief(org, camp, "green_screen");
    const b2 = await brief(org, camp, "green_screen");
    const b3 = await brief(org, camp, "skit");

    const fresh = await signUp("creator");
    const listed = (await listMarketplace(fresh)).filter((b) => b.campaignId === camp);
    expect(listed).toHaveLength(3);
    expect(listed.every((b) => /vetting/.test(b.blockedReason ?? ""))).toBe(true);

    const ana = await signUp("creator");
    await pool().query("update creators set niches = '{fitness}' where id = $1", [ana.creatorId]);
    const ig = await connected(ana, "instagram", `ana${Date.now()}`, "b");
    expect((await listMarketplace(ana)).find((b) => b.briefId === b1)?.blockedReason).toMatch(/Connect a tiktok/);
    await expect(acceptBrief(ana, b1, ig.socialAccountId)).rejects.toThrow(/runs on tiktok/);

    const tt = await connected(ana, "tiktok", `ana_tt${Date.now()}`, "b");
    const mine = (await listMarketplace(ana, { onlyMatching: true })).find((b) => b.briefId === b1)!;
    expect(mine).toMatchObject({ blockedReason: null, nicheMatch: true, accounts: [{ id: tt.socialAccountId }] });
    const { assignmentId } = await acceptBrief(ana, b1, tt.socialAccountId);
    await expect(acceptBrief(ana, b2, tt.socialAccountId)).rejects.toThrow(/already have a brief in this format/);
    await acceptBrief(ana, b3, tt.socialAccountId);

    // Someone else can't take b1 while Ana has it, and it leaves the marketplace.
    const ben = await signUp("creator");
    const benTt = await connected(ben, "tiktok", `ben${Date.now()}`, "a");
    expect((await listMarketplace(ben)).some((b) => b.briefId === b1)).toBe(false);
    await expect(acceptBrief(ben, b1, benTt.socialAccountId)).rejects.toThrow(/just took/);
    // Racing accepts: exactly one wins.
    const results = await Promise.allSettled([acceptBrief(ben, b2, benTt.socialAccountId), acceptBrief(ana, b2, tt.socialAccountId)]);
    expect(results.filter((r) => r.status === "fulfilled")).toHaveLength(1);

    // Giving it back reopens it.
    await withdrawAssignment(ana, assignmentId);
    expect((await listMarketplace(ben)).some((b) => b.briefId === b1)).toBe(true);

    // Min tier.
    const camp2 = await campaign(org, { platforms: ["tiktok"], audience: { min_tier: "a" } });
    const b4 = await brief(org, camp2);
    await expect(acceptBrief(ana, b4, tt.socialAccountId)).rejects.toThrow(/tier A/);
  });

  it("post approval: only after review, records what was approved, respects the daily cap, then takes the link", async () => {
    const org = brand.orgIds[0]!;
    const camp = await campaign(org, { platforms: ["tiktok"], cap: 5_000 });
    const cleo = await signUp("creator");
    const handle = `cleo${Date.now()}`.slice(0, 20);
    const tt = await connected(cleo, "tiktok", handle, "a");
    const formats: BriefContent["format"][] = ["green_screen", "skit", "reaction_split"];
    const assignments: string[] = [];
    for (const f of formats) assignments.push((await acceptBrief(cleo, await brief(org, camp, f), tt.socialAccountId)).assignmentId);

    const [a1, a2, a3] = assignments as [string, string, string];
    const vid = String(7_400_000_000_000_000_000n + BigInt(Math.floor(Math.random() * 1e15)));
    const confirm = { disclosure: true, ownAccountOnly: true };
    await expect(approvePost(cleo, a1, confirm)).rejects.toThrow(/pass review/);
    await approveCut(a1, org, cleo.creatorId!);
    await expect(approvePost(cleo, a1, { disclosure: true, ownAccountOnly: false })).rejects.toThrow(/Tick both/);
    await expect(submitPostUrl(cleo, a1, `https://www.tiktok.com/@${handle}/video/7412345678901234567`)).rejects.toThrow(/Approve the post/);

    const { postId } = await approvePost(cleo, a1, confirm);
    await expect(approvePost(cleo, a1, confirm)).rejects.toThrow(/already approved/);
    const audit = await pool().query("select action, data from audit_log where subject_id = $1", [postId]);
    expect(audit.rows[0]).toMatchObject({ action: "post.creator_approved", data: { caption: "this app fixed my mornings", disclosure: "#ad", handle, confirmations: confirm } });
    const post = await pool().query("select publish_status, publish_method, creator_approved_at, submission_id from posts where id = $1", [postId]);
    expect(post.rows[0]).toMatchObject({ publish_status: "pending", publish_method: "manual" });
    expect(post.rows[0].creator_approved_at).not.toBeNull();

    // TikTok cap is 2 a day per account.
    await approveCut(a2, org, cleo.creatorId!);
    await approvePost(cleo, a2, confirm);
    await approveCut(a3, org, cleo.creatorId!);
    await expect(approvePost(cleo, a3, confirm)).rejects.toThrow(/approved 2 sponsored posts/);

    // The link must be on the right platform and the connected account.
    await expect(submitPostUrl(cleo, a1, "https://youtu.be/dQw4w9WgXcQ")).rejects.toThrow(/brief is for TikTok/);
    await expect(submitPostUrl(cleo, a1, "https://www.tiktok.com/@someoneelse/video/7412345678901234567")).rejects.toThrow(/not your connected account/);
    const done = await submitPostUrl(cleo, a1, `https://www.tiktok.com/@${handle}/video/${vid}?lang=en`);
    expect(done.ownershipVerified).toBe(true);
    await expect(submitPostUrl(cleo, a2, `https://www.tiktok.com/@${handle}/video/${vid}`)).rejects.toThrow(/already submitted/);
    const detail = await getAssignment(cleo, a1);
    expect(detail).toMatchObject({ status: "posted", post: { url: `https://www.tiktok.com/@${handle.toLowerCase()}/video/${vid}`, publishStatus: "published" } });

    // Earnings: estimate from the latest snapshot, credited from the ledger.
    await pool().query("insert into metric_snapshots (org_id, post_id, horizon, views) values ($1, $2, '24h', 12345)", [org, postId]);
    await pool().query("insert into payout_ledger (org_id, campaign_id, creator_id, post_id, entry_type, amount_cents) values ($1, $2, $3, $4, 'earned', 3703)", [org, camp, cleo.creatorId, postId]);
    const e = await getEarnings(cleo);
    expect(e.totals[0]).toMatchObject({ earnedCents: 3703 });
    expect(e.posts.find((p) => p.postId === postId)).toMatchObject({ views: 12345, estimateCents: 3703, ledgerCents: 3703 });

    // Other creators see none of it.
    const other = await signUp("creator");
    await expect(getAssignment(other, a1)).rejects.toThrow(/not found/);
    expect((await getEarnings(other)).posts).toHaveLength(0);
  });

  e2e("uploads a cut to storage and queues the duplicate check", async () => {
    try {
      await r2().send(new CreateBucketCommand({ Bucket: bucket() }));
    } catch (err) {
      if (!/BucketAlready|already/i.test(String((err as Error).name) + String((err as Error).message))) throw err;
    }
    const org = brand.orgIds[0]!;
    const camp = await campaign(org, { platforms: ["youtube"] });
    const dee = await signUp("creator");
    const yt = await connected(dee, "youtube", `dee${Date.now()}`, "c");
    const { assignmentId } = await acceptBrief(dee, await brief(org, camp), yt.socialAccountId);

    await expect(createCutUpload(dee, assignmentId, { filename: "a.pdf", content_type: "application/pdf", bytes: 10 })).rejects.toThrow(/video/);
    const body = new Uint8Array(2048).fill(3);
    const ticket = await createCutUpload(dee, assignmentId, { filename: "my cut.mp4", content_type: "video/mp4", bytes: body.byteLength });
    expect(ticket.r2_key).toBe(`orgs/${org}/submissions/${ticket.submission_id}/my-cut.mp4`);
    await expect(completeCutUpload(dee, ticket.submission_id)).rejects.toThrow(/not found in storage/);
    expect((await fetch(ticket.upload_url, { method: "PUT", body, headers: { "content-type": "video/mp4" } })).status).toBe(200);
    const done = await completeCutUpload(dee, ticket.submission_id);
    const job = await pool().query("select type, payload from jobs where id = $1", [done.job_id]);
    expect(job.rows[0]).toMatchObject({ type: "fingerprint.submission", payload: { submission_id: ticket.submission_id } });
    expect((await getAssignment(dee, assignmentId)).status).toBe("cut_submitted");
    await expect(createCutUpload(dee, assignmentId, { filename: "b.mp4", content_type: "video/mp4", bytes: 10 })).rejects.toThrow(/still being checked/);
  });
});
