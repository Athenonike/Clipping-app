from __future__ import annotations

from datetime import UTC, datetime

from clipping_contracts.models import ComputeVettingPayload
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from ..config import get_settings
from ..social import Account, SocialApiError, encrypt_tokens, is_mock, recent_posts, usable_tokens
from ..vetting import score_account
from . import JobContext, PermanentError, handler


@handler("compute.vetting")
def compute_vetting(payload: ComputeVettingPayload, ctx: JobContext) -> dict[str, object]:
    """Workstream 5. Score one connected account, store the result and refresh the creator's tier."""
    conn = ctx.conn
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """select id::text, org_id, creator_id, platform::text, platform_account_id, handle,
                      follower_count, access_token_enc, refresh_token_enc, token_expires_at, revoked_at
                 from public.social_accounts where id = %s""",
            (str(payload.social_account_id),),
        )
        row = cur.fetchone()
    if row is None:
        raise PermanentError("social account not found")
    if row["revoked_at"] is not None:
        return {"skipped": "disconnected"}

    account = Account(
        id=row["id"],
        platform=row["platform"],
        platform_account_id=row["platform_account_id"],
        handle=row["handle"],
        follower_count=row["follower_count"],
        access_token_enc=row["access_token_enc"],
        refresh_token_enc=row["refresh_token_enc"],
        token_expires_at=row["token_expires_at"],
    )
    now = datetime.now(UTC)
    token: str | None = None
    try:
        if not is_mock(account):
            key = get_settings().token_encryption_key
            if key is None:
                raise PermanentError("TOKEN_ENCRYPTION_KEY is not set")
            tokens = usable_tokens(account, key.get_secret_value())
            if tokens.changed:
                access_enc, refresh_enc = encrypt_tokens(account, tokens, key.get_secret_value())
                conn.execute(
                    """update public.social_accounts set access_token_enc = %s,
                              refresh_token_enc = coalesce(%s, refresh_token_enc), token_expires_at = %s
                        where id = %s""",
                    (access_enc, refresh_enc, tokens.expires_at, account.id),
                )
                conn.commit()
            token = tokens.access
        posts, followers = recent_posts(account, token, now)
    except SocialApiError as e:
        if e.retryable:
            raise
        raise PermanentError(str(e)) from e

    result = score_account(posts, followers if followers is not None else account.follower_count, now)
    ctx.heartbeat()
    conn.execute(
        """insert into public.account_vetting
             (org_id, social_account_id, metrics, tier, bot_risk, computed_by)
           values (%s, %s, %s, %s, %s, 'job')""",
        (row["org_id"], account.id, Jsonb(result.metrics), result.tier, result.bot_risk),
    )
    conn.execute(
        """update public.social_accounts
              set follower_count = coalesce(%s, follower_count), last_synced_at = now()
            where id = %s""",
        (followers, account.id),
    )
    creator_tier = conn.execute("select public.refresh_creator_tier(%s)", (row["creator_id"],)).fetchone()
    conn.commit()
    return {
        "tier": result.tier,
        "bot_risk": result.bot_risk,
        "creator_tier": creator_tier[0] if creator_tier else None,
    }
