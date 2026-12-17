import "server-only";
import type { BriefContent, Platform } from "@clipping/contracts";
import { getPool } from "../db";
import { HttpError } from "../errors";
import type { SessionUser } from "../auth";
import { dailyPostCap, PLATFORM_LABEL } from "./config";
import { ownershipFromUrl, parsePostUrl, PostUrlError } from "./post-url";
import { requireCreator } from "./social-accounts";

/**
 * The creator's side of publishing (build plan, "Publishing path: creator-connected accounts"):
 * the creator previews the approved cut with its caption and disclosure, confirms, and approves
 * the post for one of their own accounts. Phase 1: they then post it by hand and paste the link.
 * Phase 2 (workstream 10): the same approval triggers the API post. Nothing is posted without it.
 */

export interface AssignmentDetail {
  id: string;
  status: string;
  dueAt: Date | null;
  campaign: { id: string; name: string; brandName: string; cpmCents: number; installBonusCents: number; capPerPostCents: number | null; currency: string; platforms: Platform[] };
  brief: { id: string; content: BriefContent; sourceVideoId: string | null; sourceR2Key: string | null };
  account: { id: string; platform: Platform; handle: string | null; revoked: boolean } | null;
  submission: { id: string; status: string; r2Key: string; createdAt: Date; reviewNote: string | null } | null;
  post: { id: string; url: string | null; publishStatus: string; creatorApprovedAt: Date | null; ownershipVerified: boolean | null } | null;
  trackingUrl: string | null;
  promoCode: string | null;
}

export async function getAssignment(user: SessionUser, assignmentId: string): Promise<AssignmentDetail> {
  const creatorId = requireCreator(user);
  const pool = getPool();
  const { rows } = await pool.query<{
    id: string; status: string; due_at: Date | null; campaign_id: string; campaign_name: string; brand_name: string; cpm_cents: number;
    install_bonus_cents: number; cap_per_post_cents: number | null; currency: string; platforms: Platform[]; brief_id: string;
    content: BriefContent; source_r2_key: string | null; account_id: string | null; account_platform: Platform | null;
    account_handle: string | null; account_revoked: boolean | null;
  }>(
    `select a.id, a.status, a.due_at, c.id as campaign_id, c.name as campaign_name, br.name as brand_name, c.cpm_cents,
            c.install_bonus_cents, c.cap_per_post_cents, c.currency, c.platforms::text[] as platforms, b.id as brief_id, b.content,
            sv.r2_key as source_r2_key, sa.id as account_id, sa.platform as account_platform, sa.handle as account_handle,
            (sa.revoked_at is not null) as account_revoked
       from public.assignments a
       join public.briefs b on b.id = a.brief_id
       join public.campaigns c on c.id = a.campaign_id
       join public.brands br on br.id = c.brand_id
       left join public.source_videos sv on sv.id::text = b.content->'source_clip'->>'source_video_id' and sv.org_id = a.org_id
       left join public.social_accounts sa on sa.id = a.social_account_id
      where a.id = $1 and a.creator_id = $2`,
    [assignmentId, creatorId],
  );
  const r = rows[0];
  if (!r) throw new HttpError(404, "assignment not found");

  const [sub, post, link, code] = await Promise.all([
    pool.query<{ id: string; status: string; r2_key: string; created_at: Date; reason: string | null }>(
      `select s.id, s.status, s.r2_key, s.created_at,
              (select d.reason from public.review_decisions d where d.subject_type = 'submission' and d.subject_id = s.id order by d.created_at desc limit 1) as reason
         from public.submissions s where s.assignment_id = $1 and s.status <> 'uploaded' order by s.created_at desc limit 1`,
      [assignmentId],
    ),
    pool.query<{ id: string; url: string | null; publish_status: string; creator_approved_at: Date | null; ownership_verified: boolean | null }>(
      "select id, url, publish_status, creator_approved_at, ownership_verified from public.posts where assignment_id = $1 order by created_at desc limit 1",
      [assignmentId],
    ),
    pool.query<{ code: string }>("select code from public.tracking_links where assignment_id = $1 order by created_at limit 1", [assignmentId]),
    pool.query<{ code: string }>("select code from public.promo_codes where assignment_id = $1 order by created_at limit 1", [assignmentId]),
  ]);
  const s = sub.rows[0];
  const p = post.rows[0];
  const appUrl = process.env.NEXT_PUBLIC_APP_URL ?? "http://localhost:3000";
  return {
    id: r.id,
    status: r.status,
    dueAt: r.due_at,
    campaign: { id: r.campaign_id, name: r.campaign_name, brandName: r.brand_name, cpmCents: r.cpm_cents, installBonusCents: r.install_bonus_cents, capPerPostCents: r.cap_per_post_cents, currency: r.currency, platforms: r.platforms },
    brief: { id: r.brief_id, content: r.content, sourceVideoId: r.content.source_clip?.source_video_id ?? null, sourceR2Key: r.source_r2_key },
    account: r.account_id ? { id: r.account_id, platform: r.account_platform!, handle: r.account_handle, revoked: !!r.account_revoked } : null,
    submission: s ? { id: s.id, status: s.status, r2Key: s.r2_key, createdAt: s.created_at, reviewNote: s.reason } : null,
    post: p ? { id: p.id, url: p.url, publishStatus: p.publish_status, creatorApprovedAt: p.creator_approved_at, ownershipVerified: p.ownership_verified } : null,
    trackingUrl: link.rows[0] ? `${appUrl}/r/${link.rows[0].code}` : null,
    promoCode: code.rows[0]?.code ?? null,
  };
}

export interface ApprovalConfirmations {
  /** "I'll turn on the paid-partnership / branded-content label." */
  disclosure: boolean;
  /** "I'll post this exact cut only to @handle, once." */
  ownAccountOnly: boolean;
}

/** The creator's tap on "Approve this post". Records exactly what they approved. */
export async function approvePost(user: SessionUser, assignmentId: string, confirm: ApprovalConfirmations): Promise<{ postId: string }> {
  const creatorId = requireCreator(user);
  if (!confirm.disclosure || !confirm.ownAccountOnly) throw new HttpError(400, "Tick both boxes to approve the post.");
  const pool = getPool();
  const client = await pool.connect();
  try {
    await client.query("begin");
    const { rows } = await client.query<{ org_id: string; status: string; social_account_id: string | null; content: BriefContent }>(
      `select a.org_id, a.status, a.social_account_id, b.content
         from public.assignments a join public.briefs b on b.id = a.brief_id
        where a.id = $1 and a.creator_id = $2 for update of a`,
      [assignmentId, creatorId],
    );
    const a = rows[0];
    if (!a) throw new HttpError(404, "assignment not found");
    if (a.status !== "approved") throw new HttpError(409, "Your cut has to pass review before you can approve the post.");
    const { rows: existing } = await client.query("select 1 from public.posts where assignment_id = $1 and creator_approved_at is not null", [assignmentId]);
    if (existing.length) throw new HttpError(409, "You already approved this post.");

    const { rows: subs } = await client.query<{ id: string }>(
      "select id from public.submissions where assignment_id = $1 and status = 'approved' order by created_at desc limit 1",
      [assignmentId],
    );
    const submissionId = subs[0]?.id;
    if (!submissionId) throw new HttpError(409, "No approved cut found for this brief.");

    const { rows: acct } = await client.query<{ id: string; platform: Platform; handle: string | null }>(
      "select id, platform, handle from public.social_accounts where id = $1 and creator_id = $2 and revoked_at is null for update",
      [a.social_account_id, creatorId],
    );
    const account = acct[0];
    if (!account) throw new HttpError(409, "The account for this brief is disconnected. Reconnect it first.");

    // Daily cap per account (UTC day). The row lock above serialises approvals on one account.
    const cap = dailyPostCap(account.platform);
    const { rows: today } = await client.query<{ n: number }>(
      "select count(*)::int as n from public.posts where social_account_id = $1 and creator_approved_at >= date_trunc('day', now() at time zone 'utc') at time zone 'utc'",
      [account.id],
    );
    if (today[0]!.n >= cap) {
      throw new HttpError(429, `You've approved ${cap} sponsored posts on this ${PLATFORM_LABEL[account.platform]} account today. More would hurt your reach; approve this one tomorrow.`);
    }

    const { rows: post } = await client.query<{ id: string }>(
      `insert into public.posts (org_id, assignment_id, submission_id, creator_id, social_account_id, platform, publish_method, publish_status, creator_approved_at)
       values ($1, $2, $3, $4, $5, $6, 'manual', 'pending', now()) returning id`,
      [a.org_id, assignmentId, submissionId, creatorId, account.id, account.platform],
    );
    const postId = post[0]!.id;
    await client.query(
      `insert into public.audit_log (org_id, actor_id, action, subject_type, subject_id, data)
       values ($1, $2, 'post.creator_approved', 'post', $3, $4)`,
      [a.org_id, user.id, postId, {
        assignment_id: assignmentId, submission_id: submissionId, social_account_id: account.id, platform: account.platform,
        handle: account.handle, caption: a.content.caption ?? null, disclosure: a.content.disclosure, confirmations: confirm,
      }],
    );
    await client.query("commit");
    return { postId };
  } catch (err) {
    await client.query("rollback");
    throw err;
  } finally {
    client.release();
  }
}

/**
 * Phase 1: the creator posted by hand and pastes the link. Metric pulls are scheduled by the
 * outcome-tracking sweep (media-outcomes), which picks up every published post.
 */
export async function submitPostUrl(user: SessionUser, assignmentId: string, rawUrl: string): Promise<{ postId: string; ownershipVerified: boolean | null }> {
  const creatorId = requireCreator(user);
  let parsed;
  try {
    parsed = parsePostUrl(rawUrl);
  } catch (err) {
    if (err instanceof PostUrlError) throw new HttpError(400, err.message);
    throw err;
  }
  const pool = getPool();
  const client = await pool.connect();
  try {
    await client.query("begin");
    const { rows } = await client.query<{ id: string; org_id: string; platform: Platform; url: string | null; handle: string | null }>(
      `select p.id, p.org_id, p.platform, p.url, sa.handle
         from public.posts p left join public.social_accounts sa on sa.id = p.social_account_id
        where p.assignment_id = $1 and p.creator_id = $2 and p.creator_approved_at is not null
        order by p.created_at desc limit 1 for update of p`,
      [assignmentId, creatorId],
    );
    const p = rows[0];
    if (!p) throw new HttpError(409, "Approve the post before submitting its link.");
    if (p.url) throw new HttpError(409, "You already submitted the link for this post.");
    if (parsed.platform !== p.platform) throw new HttpError(400, `This brief is for ${PLATFORM_LABEL[p.platform]}, but that's a ${PLATFORM_LABEL[parsed.platform]} link.`);
    const owned = ownershipFromUrl(parsed, p.handle);
    if (owned === false) throw new HttpError(400, `That post is on @${parsed.handle}, not your connected account @${p.handle}.`);

    await client.query(
      `update public.posts set url = $2, platform_post_id = $3, posted_at = now(), publish_status = 'published', ownership_verified = $4
        where id = $1`,
      [p.id, parsed.url, parsed.postId, owned],
    );
    await client.query("update public.assignments set status = 'posted' where id = $1", [assignmentId]);
    await client.query("commit");
    return { postId: p.id, ownershipVerified: owned };
  } catch (err) {
    await client.query("rollback");
    if ((err as { code?: string }).code === "23505") throw new HttpError(409, "That post's link was already submitted.");
    throw err;
  } finally {
    client.release();
  }
}
