// Integration tests against a real Postgres with all migrations applied.
// Run `pnpm db:test-reset` first (DATABASE_URL must point at a throwaway database).
import pg from "pg";
import { afterAll, beforeAll, describe, expect, it } from "vitest";
import * as contracts from "@clipping/contracts";
import { enqueueJob, getJob } from "./queue.js";

const url = process.env.DATABASE_URL;
const d = url ? describe : describe.skip;

let pool: pg.Pool;

beforeAll(() => {
  if (url) pool = new pg.Pool({ connectionString: url, max: 4 });
});
afterAll(async () => {
  await pool?.end();
});

async function createUser(meta: Record<string, unknown>, email = `${crypto.randomUUID()}@test.local`) {
  const { rows } = await pool.query<{ id: string }>(
    "insert into auth.users (email, raw_user_meta_data) values ($1, $2) returning id",
    [email, JSON.stringify(meta)],
  );
  return rows[0]!.id;
}

/** Run `fn` as an authenticated end user, inside a transaction that is always rolled back. */
async function asUser<T>(userId: string, fn: (c: pg.PoolClient) => Promise<T>): Promise<T> {
  const c = await pool.connect();
  try {
    await c.query("begin");
    await c.query("select set_config('request.jwt.claims', $1, true)", [JSON.stringify({ sub: userId, role: "authenticated" })]);
    await c.query("set local role authenticated");
    return await fn(c);
  } finally {
    await c.query("rollback");
    c.release();
  }
}

async function orgOf(userId: string) {
  const { rows } = await pool.query<{ org_id: string }>("select org_id from memberships where user_id = $1", [userId]);
  return rows[0]!.org_id;
}

async function seedCampaign(orgId: string, status = "active") {
  const { rows: b } = await pool.query<{ id: string }>("insert into brands (org_id, name) values ($1, 'Acme') returning id", [orgId]);
  const { rows: c } = await pool.query<{ id: string }>(
    "insert into campaigns (org_id, brand_id, name, status) values ($1, $2, 'Launch', $3) returning id",
    [orgId, b[0]!.id, status],
  );
  return { brandId: b[0]!.id, campaignId: c[0]!.id };
}

async function seedBrief(orgId: string, campaignId: string, status = "open") {
  const sv = (
    await pool.query<{ id: string }>(
      "insert into source_videos (org_id, campaign_id, r2_key, status) values ($1, $2, $3, 'ready') returning id",
      [orgId, campaignId, `orgs/${orgId}/source/${crypto.randomUUID()}/a.mp4`],
    )
  ).rows[0]!.id;
  const m = (await pool.query<{ id: string }>("insert into moments (org_id, source_video_id, start_s, end_s) values ($1, $2, 1, 8) returning id", [orgId, sv])).rows[0]!.id;
  const h = (await pool.query<{ id: string }>("insert into hooks (org_id, moment_id, text, hook_type) values ($1, $2, 'POV: you', 'pov') returning id", [orgId, m])).rows[0]!.id;
  const v = (
    await pool.query<{ id: string }>(
      "insert into variants (org_id, campaign_id, moment_id, hook_id, format, length_s, status) values ($1, $2, $3, $4, 'green_screen', 20, 'selected') returning id",
      [orgId, campaignId, m, h],
    )
  ).rows[0]!.id;
  const content: contracts.BriefContent = {
    hook_line: "POV: you",
    hook_type: "pov",
    format: "green_screen",
    shots: [{ description: "Face to camera" }],
    source_clip: { source_video_id: sv, start_s: 1, end_s: 8 },
    cta: "Link in bio",
    disclosure: "#ad",
  };
  contracts.validate("BriefContent", content);
  const brief = (
    await pool.query<{ id: string }>(
      "insert into briefs (org_id, campaign_id, variant_id, status, content) values ($1, $2, $3, $4, $5) returning id",
      [orgId, campaignId, v, status, JSON.stringify(content)],
    )
  ).rows[0]!.id;
  return { sourceVideoId: sv, momentId: m, hookId: h, variantId: v, briefId: brief };
}

d("schema", () => {
  it("Postgres enums match the contracts", async () => {
    const pairs: Array<[string, readonly string[]]> = [
      ["platform", contracts.PlatformValues],
      ["platform_role", contracts.PlatformRoleValues],
      ["hook_type", contracts.HookTypeValues],
      ["video_format", contracts.VideoFormatValues],
      ["metric_horizon", contracts.MetricHorizonValues],
      ["conversion_event_type", contracts.ConversionEventTypeValues],
      ["experiment_arm", contracts.ExperimentArmValues],
      ["predicted_band", contracts.PredictedBandValues],
      ["job_status", contracts.JobStatusValues],
      ["ledger_entry_type", contracts.LedgerEntryTypeValues],
    ];
    for (const [typname, values] of pairs) {
      const { rows } = await pool.query<{ v: string }>(
        `select e.enumlabel as v from pg_enum e join pg_type t on t.oid = e.enumtypid
          join pg_namespace n on n.oid = t.typnamespace where n.nspname = 'public' and t.typname = $1 order by e.enumsortorder`,
        [typname],
      );
      expect(rows.map((r) => r.v), typname).toEqual([...values]);
    }
  });

  it("every table has RLS on and an org_id, except the platform-wide ones", async () => {
    const global = new Set(["orgs", "profiles", "memberships", "public_videos", "patterns", "model_versions", "bandit_arms",
      // Pattern library (virality V2): platform-wide, admin-read only.
      "pattern_builds", "public_video_patterns", "corpus_api_calls"]);
    const { rows } = await pool.query<{ tablename: string; rowsecurity: boolean; has_org: boolean }>(
      `select t.tablename, t.rowsecurity,
              exists (select 1 from information_schema.columns c where c.table_schema = 'public' and c.table_name = t.tablename and c.column_name = 'org_id') as has_org
         from pg_tables t where t.schemaname = 'public'`,
    );
    expect(rows.length).toBeGreaterThan(30);
    for (const r of rows) {
      expect(r.rowsecurity, `${r.tablename} RLS`).toBe(true);
      if (!global.has(r.tablename)) expect(r.has_org, `${r.tablename} org_id`).toBe(true);
    }
  });
});

d("signup trigger", () => {
  it("creates profile, brand org and membership for a brand", async () => {
    const id = await createUser({ role: "brand", org_name: "Acme Apps" });
    const { rows } = await pool.query(
      "select p.platform_role, o.kind, o.name, m.role from profiles p join memberships m on m.user_id = p.id join orgs o on o.id = m.org_id where p.id = $1",
      [id],
    );
    expect(rows).toEqual([{ platform_role: "brand", kind: "brand", name: "Acme Apps", role: "owner" }]);
  });

  it("creates a creator row for a creator", async () => {
    const id = await createUser({ role: "creator", display_name: "sam" });
    const { rows } = await pool.query("select c.display_name, c.tier from creators c where c.user_id = $1", [id]);
    expect(rows).toEqual([{ display_name: "sam", tier: "unvetted" }]);
  });

  it("never grants admin from signup metadata", async () => {
    const id = await createUser({ role: "admin" });
    const { rows } = await pool.query("select platform_role from profiles where id = $1", [id]);
    expect(rows[0]!.platform_role).toBe("creator");
  });

  it("blocks users from promoting themselves", async () => {
    const id = await createUser({ role: "brand" });
    await expect(asUser(id, (c) => c.query("update profiles set platform_role = 'admin' where id = $1", [id]))).rejects.toThrow();
    await expect(asUser(id, (c) => c.query("update profiles set display_name = 'New' where id = $1", [id]))).resolves.toBeTruthy();
  });
});

d("row-level security", () => {
  it("keeps brands out of each other's campaigns", async () => {
    const a = await createUser({ role: "brand" });
    const b = await createUser({ role: "brand" });
    const { campaignId } = await seedCampaign(await orgOf(a), "draft");
    const seenByA = await asUser(a, (c) => c.query("select id from campaigns where id = $1", [campaignId]));
    const seenByB = await asUser(b, (c) => c.query("select id from campaigns where id = $1", [campaignId]));
    expect(seenByA.rowCount).toBe(1);
    expect(seenByB.rowCount).toBe(0);
  });

  it("shows creators open briefs only, and their own assignments", async () => {
    const brand = await createUser({ role: "brand" });
    const creator = await createUser({ role: "creator" });
    const org = await orgOf(brand);
    const { campaignId } = await seedCampaign(org);
    const open = await seedBrief(org, campaignId, "open");
    const draft = await seedBrief(org, campaignId, "draft");
    const seen = await asUser(creator, (c) => c.query<{ id: string }>("select id from briefs where campaign_id = $1", [campaignId]));
    expect(seen.rows.map((r) => r.id)).toEqual([open.briefId]);
    expect(seen.rows.map((r) => r.id)).not.toContain(draft.briefId);
    const sv = await asUser(creator, (c) => c.query("select id from source_videos where id = $1", [open.sourceVideoId]));
    expect(sv.rowCount).toBe(0);
  });

  it("hides OAuth token columns from end users", async () => {
    const creator = await createUser({ role: "creator" });
    const { rows } = await pool.query<{ id: string; org_id: string }>("select id, org_id from creators where user_id = $1", [creator]);
    await pool.query(
      "insert into social_accounts (org_id, creator_id, platform, platform_account_id, access_token_enc) values ($1, $2, 'tiktok', $3, '\\x00')",
      [rows[0]!.org_id, rows[0]!.id, crypto.randomUUID()],
    );
    await expect(asUser(creator, (c) => c.query("select handle from social_accounts"))).resolves.toBeTruthy();
    await expect(asUser(creator, (c) => c.query("select access_token_enc from social_accounts"))).rejects.toThrow(/permission denied/);
  });

  it("does not let end users enqueue jobs", async () => {
    const u = await createUser({ role: "brand" });
    await expect(asUser(u, (c) => c.query("select public.enqueue_job('system.ping', '{}'::jsonb)"))).rejects.toThrow(/permission denied/);
  });

  it("does not let brands activate their own campaigns", async () => {
    const u = await createUser({ role: "brand" });
    const { campaignId } = await seedCampaign(await orgOf(u), "draft");
    const r = await asUser(u, (c) => c.query("update campaigns set name = 'Renamed' where id = $1", [campaignId]));
    expect(r.rowCount).toBe(1);
    await expect(asUser(u, (c) => c.query("update campaigns set status = 'active' where id = $1", [campaignId]))).rejects.toThrow(/row-level security/);
  });
});

d("append-only tables", () => {
  it("rejects updates and deletes on the payout ledger", async () => {
    const brand = await createUser({ role: "brand" });
    const creator = await createUser({ role: "creator" });
    const org = await orgOf(brand);
    const { campaignId } = await seedCampaign(org);
    const creatorId = (await pool.query<{ id: string }>("select id from creators where user_id = $1", [creator])).rows[0]!.id;
    const { rows } = await pool.query<{ id: string }>(
      "insert into payout_ledger (org_id, campaign_id, creator_id, entry_type, amount_cents) values ($1, $2, $3, 'earned', 1250) returning id",
      [org, campaignId, creatorId],
    );
    await expect(pool.query("update payout_ledger set amount_cents = 1 where id = $1", [rows[0]!.id])).rejects.toThrow(/append-only/);
    await expect(pool.query("delete from payout_ledger where id = $1", [rows[0]!.id])).rejects.toThrow(/append-only/);
    const bal = await pool.query("select earned_cents from creator_balances where creator_id = $1", [creatorId]);
    expect(Number(bal.rows[0]!.earned_cents)).toBe(1250);
  });

  it("rejects overwriting a metric snapshot", async () => {
    const brand = await createUser({ role: "brand" });
    const creator = await createUser({ role: "creator" });
    const org = await orgOf(brand);
    const { campaignId } = await seedCampaign(org);
    const { briefId } = await seedBrief(org, campaignId);
    const creatorId = (await pool.query<{ id: string }>("select id from creators where user_id = $1", [creator])).rows[0]!.id;
    const a = (await pool.query<{ id: string }>("insert into assignments (org_id, campaign_id, brief_id, creator_id) values ($1, $2, $3, $4) returning id", [org, campaignId, briefId, creatorId])).rows[0]!.id;
    const p = (await pool.query<{ id: string }>("insert into posts (org_id, assignment_id, creator_id, platform) values ($1, $2, $3, 'tiktok') returning id", [org, a, creatorId])).rows[0]!.id;
    await pool.query("insert into metric_snapshots (org_id, post_id, horizon, views) values ($1, $2, '1h', 100)", [org, p]);
    await expect(pool.query("update metric_snapshots set views = 1000 where post_id = $1", [p])).rejects.toThrow(/append-only/);
    await expect(pool.query("insert into metric_snapshots (org_id, post_id, horizon, views) values ($1, $2, '1h', 200)", [org, p])).rejects.toThrow(/duplicate key/);
    // The creator can see their own post's metrics.
    const seen = await asUser(creator, (c) => c.query("select views from metric_snapshots where post_id = $1", [p]));
    expect(seen.rowCount).toBe(1);
  });

  it("rejects cross-org children via composite foreign keys", async () => {
    const a = await createUser({ role: "brand" });
    const b = await createUser({ role: "brand" });
    const { campaignId } = await seedCampaign(await orgOf(a));
    await expect(
      pool.query("insert into source_videos (org_id, campaign_id, r2_key) values ($1, $2, $3)", [await orgOf(b), campaignId, crypto.randomUUID()]),
    ).rejects.toThrow(/foreign key/);
  });
});

d("job queue", () => {
  const worker = "test-worker";
  const claim = async (types: string[], lease = 300) =>
    (await pool.query("select * from public.claim_jobs($1, $2, 10, $3)", [worker, types, lease])).rows;

  it("enqueues, claims and completes", async () => {
    const nonce = crypto.randomUUID();
    const id = await enqueueJob(pool, "system.ping", { nonce });
    const claimed = await claim(["system.ping"]);
    expect(claimed.map((j) => j.id)).toContain(id);
    expect(claimed.find((j) => j.id === id)!.attempts).toBe(1);
    expect((await pool.query("select public.complete_job($1, $2, $3::jsonb) as ok", [id, worker, JSON.stringify({ nonce })])).rows[0]!.ok).toBe(true);
    const job = await getJob(pool, id);
    expect(job?.status).toBe("succeeded");
    expect(job?.result).toEqual({ nonce });
  });

  it("validates payloads before enqueueing", async () => {
    await expect(enqueueJob(pool, "ingest.video", { source_video_id: "not-a-uuid" })).rejects.toThrow(contracts.ContractError);
  });

  it("dedupes live jobs by key", async () => {
    const key = `k-${crypto.randomUUID()}`;
    const one = await enqueueJob(pool, "compute.outcome", { post_id: crypto.randomUUID() }, { dedupeKey: key });
    const two = await enqueueJob(pool, "compute.outcome", { post_id: crypto.randomUUID() }, { dedupeKey: key });
    expect(two).toBe(one);
  });

  it("retries with backoff, then marks dead", async () => {
    const id = await enqueueJob(pool, "pull.metrics", { post_id: crypto.randomUUID(), horizon: "1h" }, { maxAttempts: 2 });
    await claim(["pull.metrics"]);
    const s1 = (await pool.query("select public.fail_job($1, $2, 'boom') as s", [id, worker])).rows[0]!.s;
    expect(s1).toBe("queued");
    await pool.query("update jobs set run_at = now() where id = $1", [id]);
    await claim(["pull.metrics"]);
    const s2 = (await pool.query("select public.fail_job($1, $2, 'boom again') as s", [id, worker])).rows[0]!.s;
    expect(s2).toBe("dead");
  });

  it("reclaims a job whose lease expired", async () => {
    const id = await enqueueJob(pool, "compute.vetting", { social_account_id: crypto.randomUUID() });
    await claim(["compute.vetting"], 300);
    await pool.query("update jobs set lease_expires_at = now() - interval '1 second' where id = $1", [id]);
    const again = await claim(["compute.vetting"]);
    expect(again.find((j) => j.id === id)?.attempts).toBe(2);
  });
});
