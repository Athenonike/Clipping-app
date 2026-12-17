"""Connected social accounts: decrypt tokens, refresh them before they expire, flag ones to reconnect.

Refreshed tokens are saved on their own connection and committed at once, so a job that fails later can't roll
back a rotated TikTok refresh token. The row lock serializes refreshes across workers.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, TypeVar
from uuid import UUID

import psycopg
from psycopg.rows import dict_row

from .. import crypto
from ..config import Settings
from ..handlers import PermanentError
from .platforms import AuthExpired, AuthRevoked, Credentials, PlatformClient

T = TypeVar("T")
MOCK_ACCOUNT_PREFIX = "mock_"
REFRESH_EARLY = timedelta(minutes=5)

# Tokens are encrypted with no associated data (aad=""), the default on both sides
# (apps/web/src/lib/crypto.ts encryptToken, media.crypto.encrypt). Whoever stores them must do the same.
TOKEN_AAD = b""


@dataclass(frozen=True)
class Account:
    id: UUID
    org_id: UUID
    creator_id: UUID
    platform: str
    platform_account_id: str
    token_expires_at: datetime | None
    revoked_at: datetime | None
    has_token: bool

    @property
    def is_mock(self) -> bool:
        """Connected by the creator portal's mock OAuth (no real platform account behind it)."""
        return self.platform_account_id.startswith(MOCK_ACCOUNT_PREFIX)


_COLUMNS = (
    "id, org_id, creator_id, platform::text as platform, platform_account_id, token_expires_at, revoked_at,"
    " access_token_enc, refresh_token_enc"
)


def load_account(conn: psycopg.Connection[Any], account_id: UUID) -> Account | None:
    with conn.cursor(row_factory=dict_row) as cur:
        sql = f"select {_COLUMNS} from public.social_accounts where id = %s"  # noqa: S608
        row = cur.execute(sql, (account_id,)).fetchone()
    if row is None:
        return None
    return Account(
        id=row["id"],
        org_id=row["org_id"],
        creator_id=row["creator_id"],
        platform=row["platform"],
        platform_account_id=row["platform_account_id"],
        token_expires_at=row["token_expires_at"],
        revoked_at=row["revoked_at"],
        has_token=row["access_token_enc"] is not None,
    )


class CredentialStore:
    def __init__(self, settings: Settings, now: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self._settings = settings
        self._now = now

    def _key(self) -> str:
        key = self._settings.token_encryption_key
        if key is None:
            raise PermanentError("TOKEN_ENCRYPTION_KEY is not set; cannot read social account tokens")
        return key.get_secret_value()

    def _read(self, conn: psycopg.Connection[Any], account: Account, lock: bool) -> tuple[Credentials, Any]:
        sql = (
            "select access_token_enc, refresh_token_enc, token_expires_at"
            " from public.social_accounts where id = %s"
        )
        if lock:
            sql += " for update"
        row = conn.execute(sql, (account.id,)).fetchone()
        if row is None or row[0] is None:
            raise PermanentError(f"social account {account.id} has no stored token")
        key = self._key()
        creds = Credentials(
            access_token=crypto.decrypt(bytes(row[0]), key, TOKEN_AAD),
            refresh_token=crypto.decrypt(bytes(row[1]), key, TOKEN_AAD) if row[1] is not None else None,
            platform_account_id=account.platform_account_id,
        )
        return creds, row[2]

    def credentials(self, account: Account) -> Credentials:
        if self._settings.outcomes_fake_platforms or account.is_mock:
            return Credentials("fake-access", "fake-refresh", account.platform_account_id)
        if account.revoked_at is not None:
            raise PermanentError(
                f"social account {account.id} was disconnected; the creator must reconnect it"
            )
        with psycopg.connect(self._settings.database_url) as conn:
            creds, _ = self._read(conn, account, lock=False)
        return creds

    def refresh(self, account: Account, client: PlatformClient, stale: Credentials) -> Credentials:
        """Refresh under a row lock. If another worker already refreshed, use its token instead."""
        with psycopg.connect(self._settings.database_url) as conn:
            creds, _ = self._read(conn, account, lock=True)
            if creds.access_token != stale.access_token:
                conn.commit()
                return creds
            try:
                fresh = client.refresh(creds)
            except AuthRevoked:
                conn.execute(
                    "update public.social_accounts set revoked_at = now() where id = %s", (account.id,)
                )
                conn.commit()
                raise
            key = self._key()
            expires = self._now() + timedelta(seconds=fresh.expires_in_s) if fresh.expires_in_s else None
            refresh_token = fresh.refresh_token or creds.refresh_token
            conn.execute(
                "update public.social_accounts set access_token_enc = %s, refresh_token_enc = %s,"
                " token_expires_at = %s where id = %s",
                (
                    crypto.encrypt(fresh.access_token, key, TOKEN_AAD),
                    crypto.encrypt(refresh_token, key, TOKEN_AAD) if refresh_token else None,
                    expires,
                    account.id,
                ),
            )
            conn.commit()
            return Credentials(fresh.access_token, refresh_token, account.platform_account_id)

    def call(self, account: Account, client: PlatformClient, fn: Callable[[Credentials], T]) -> T:
        """Run `fn` with valid credentials: refresh first if the token is about to expire, and once more
        if the platform rejects it. A failed refresh marks the account disconnected and fails the job."""
        try:
            creds = self.credentials(account)
            if (
                not (self._settings.outcomes_fake_platforms or account.is_mock)
                and account.token_expires_at is not None
                and account.token_expires_at < self._now() + REFRESH_EARLY
            ):
                creds = self.refresh(account, client, creds)
            try:
                return fn(creds)
            except AuthExpired:
                return fn(self.refresh(account, client, creds))
        except (AuthRevoked, AuthExpired) as exc:
            raise PermanentError(
                f"{account.platform} account {account.id} needs reconnecting: {exc}"
            ) from exc
