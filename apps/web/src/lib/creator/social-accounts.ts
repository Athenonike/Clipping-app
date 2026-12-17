import "server-only";
import type { Platform } from "@clipping/contracts";
import { enqueueJob, getPool } from "../db";
import { decryptToken, encryptToken } from "../crypto";
import { HttpError } from "../errors";
import type { SessionUser } from "../auth";
import { providerFor, type OAuthProvider, type TokenSet } from "./oauth";

/**
 * Tokens are encrypted with no associated data (aad ""), the format the media service reads them in
 * (services/media/src/media/outcomes/accounts.py TOKEN_AAD, and media/social.py).
 */
export const TOKEN_AAD = "";

export function requireCreator(user: SessionUser): string {
  if (!user.creatorId) throw new HttpError(403, "only creators can do this");
  return user.creatorId;
}

/**
 * Finish an OAuth connection: exchange the code, read the profile, store encrypted tokens and
 * queue vetting. Reconnecting the same account updates it in place.
 */
export async function connectAccount(
  user: SessionUser,
  platform: Platform,
  code: string,
  redirectUri: string,
  provider: OAuthProvider = providerFor(platform),
): Promise<{ socialAccountId: string; jobId: string }> {
  const creatorId = requireCreator(user);
  const tokens = await provider.exchangeCode(code, redirectUri);
  const profile = await provider.profile(tokens.accessToken);
  if (platform === "instagram" && profile.isProfessional === false) {
    throw new HttpError(422, "Switch this Instagram account to a Creator or Business account first (Settings → Account type), then connect again.");
  }

  const pool = getPool();
  const client = await pool.connect();
  try {
    await client.query("begin");
    const { rows: c } = await client.query<{ org_id: string }>("select org_id from public.creators where id = $1", [creatorId]);
    const orgId = c[0]?.org_id;
    if (!orgId) throw new HttpError(404, "creator not found");

    const { rows: existing } = await client.query<{ id: string; creator_id: string }>(
      "select id, creator_id from public.social_accounts where platform = $1 and platform_account_id = $2 for update",
      [platform, profile.platformAccountId],
    );
    if (existing[0] && existing[0].creator_id !== creatorId) {
      throw new HttpError(409, "This account is already connected to another creator. Contact support if it is yours.");
    }

    const aad = TOKEN_AAD;
    const access = encryptToken(tokens.accessToken, aad);
    const refresh = tokens.refreshToken ? encryptToken(tokens.refreshToken, aad) : null;
    const { rows } = await client.query<{ id: string }>(
      `insert into public.social_accounts
         (org_id, creator_id, platform, platform_account_id, handle, is_professional, access_token_enc, refresh_token_enc,
          token_expires_at, scopes, follower_count, connected_at, revoked_at, last_synced_at)
       values ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, now(), null, now())
       on conflict (platform, platform_account_id) do update set
         handle = excluded.handle, is_professional = excluded.is_professional,
         access_token_enc = excluded.access_token_enc,
         refresh_token_enc = coalesce(excluded.refresh_token_enc, public.social_accounts.refresh_token_enc),
         token_expires_at = excluded.token_expires_at, scopes = excluded.scopes, follower_count = excluded.follower_count,
         connected_at = now(), revoked_at = null, last_synced_at = now()
       returning id`,
      [orgId, creatorId, platform, profile.platformAccountId, profile.handle, profile.isProfessional, access, refresh,
        tokens.expiresAt, tokens.scopes, profile.followerCount],
    );
    const socialAccountId = rows[0]!.id;
    await client.query(
      "insert into public.audit_log (org_id, actor_id, action, subject_type, subject_id, data) values ($1, $2, 'social_account.connected', 'social_account', $3, $4)",
      [orgId, user.id, socialAccountId, { platform, handle: profile.handle, scopes: tokens.scopes }],
    );
    const jobId = await enqueueJob(client, "compute.vetting", { social_account_id: socialAccountId }, { orgId, dedupeKey: `compute.vetting:${socialAccountId}` });
    await client.query("commit");
    return { socialAccountId, jobId };
  } catch (err) {
    await client.query("rollback");
    throw err;
  } finally {
    client.release();
  }
}

/** Disconnect: drop our tokens and stop using the account. Vetting history stays (append-only). */
export async function disconnectAccount(user: SessionUser, socialAccountId: string): Promise<void> {
  const creatorId = requireCreator(user);
  const pool = getPool();
  const client = await pool.connect();
  try {
    await client.query("begin");
    const { rows } = await client.query<{ org_id: string }>(
      `update public.social_accounts
          set revoked_at = now(), access_token_enc = null, refresh_token_enc = null, token_expires_at = null
        where id = $1 and creator_id = $2 and revoked_at is null
        returning org_id`,
      [socialAccountId, creatorId],
    );
    if (!rows[0]) throw new HttpError(404, "account not found");
    await client.query(
      "insert into public.audit_log (org_id, actor_id, action, subject_type, subject_id) values ($1, $2, 'social_account.disconnected', 'social_account', $3)",
      [rows[0].org_id, user.id, socialAccountId],
    );
    await client.query("select public.refresh_creator_tier($1)", [creatorId]);
    await client.query("commit");
  } catch (err) {
    await client.query("rollback");
    throw err;
  } finally {
    client.release();
  }
}

/** A usable access token for server-side calls, refreshed and re-stored if it expires within 5 minutes. */
export async function getAccessToken(socialAccountId: string, providerOverride?: OAuthProvider): Promise<string> {
  const pool = getPool();
  const { rows } = await pool.query<{
    platform: Platform; platform_account_id: string; access_token_enc: Buffer | null; refresh_token_enc: Buffer | null;
    token_expires_at: Date | null; revoked_at: Date | null;
  }>(
    "select platform, platform_account_id, access_token_enc, refresh_token_enc, token_expires_at, revoked_at from public.social_accounts where id = $1",
    [socialAccountId],
  );
  const a = rows[0];
  if (!a || a.revoked_at || !a.access_token_enc) throw new HttpError(409, "account is disconnected; ask the creator to reconnect");
  const aad = TOKEN_AAD;
  const accessToken = decryptToken(a.access_token_enc, aad);
  if (!a.token_expires_at || a.token_expires_at.getTime() - Date.now() > 5 * 60_000) return accessToken;

  const provider = providerOverride ?? providerFor(a.platform);
  const refreshToken = a.refresh_token_enc ? decryptToken(a.refresh_token_enc, aad) : null;
  const next: TokenSet = await provider.refresh({ accessToken, refreshToken });
  await pool.query(
    `update public.social_accounts set access_token_enc = $2, refresh_token_enc = coalesce($3, refresh_token_enc), token_expires_at = $4
      where id = $1`,
    [socialAccountId, encryptToken(next.accessToken, aad), next.refreshToken ? encryptToken(next.refreshToken, aad) : null, next.expiresAt],
  );
  return next.accessToken;
}
