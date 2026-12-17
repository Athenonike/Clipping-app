"""Integration tests: need a migrated database (pnpm db:test-reset) and MEDIA_DB_TESTS=1."""

import json
import uuid

import psycopg

from media.config import Settings
from media.handlers import _HANDLERS, PermanentError
from media.worker import drain


def _enqueue(conn: psycopg.Connection, type_: str, payload: dict) -> uuid.UUID:
    row = conn.execute("select public.enqueue_job(%s, %s::jsonb)", (type_, json.dumps(payload))).fetchone()
    conn.commit()
    assert row
    return row[0]


def _job(conn: psycopg.Connection, job_id: uuid.UUID) -> tuple:
    row = conn.execute(
        "select status, result, last_error, attempts from jobs where id = %s", (job_id,)
    ).fetchone()
    assert row
    return row


def test_ping_round_trip(db_url: str) -> None:
    settings = Settings(database_url=db_url)
    with psycopg.connect(db_url) as conn:
        nonce = uuid.uuid4().hex
        jid = _enqueue(conn, "system.ping", {"nonce": nonce})
        assert drain(conn, settings, "pytest", ["system.ping"]) >= 1
        status, result, _, _ = _job(conn, jid)
        assert status == "succeeded"
        assert result["nonce"] == nonce
        assert result["worker"] == "pytest"


def test_invalid_payload_fails_without_retry(db_url: str) -> None:
    settings = Settings(database_url=db_url)
    with psycopg.connect(db_url) as conn:
        jid = _enqueue(conn, "system.ping", {"wrong": 1})
        drain(conn, settings, "pytest", ["system.ping"])
        status, _, err, attempts = _job(conn, jid)
        assert status == "failed"
        assert "invalid payload" in err
        assert attempts == 1


def test_handler_errors_retry_and_permanent_errors_do_not(db_url: str) -> None:
    settings = Settings(database_url=db_url)
    calls: list[str] = []

    def flaky(payload, ctx):  # type: ignore[no-untyped-def]
        calls.append(payload.nonce)
        if payload.nonce == "permanent":
            raise PermanentError("bad input")
        raise RuntimeError("transient")

    original = _HANDLERS["system.ping"]
    _HANDLERS["system.ping"] = flaky
    try:
        with psycopg.connect(db_url) as conn:
            a = _enqueue(conn, "system.ping", {"nonce": "transient"})
            b = _enqueue(conn, "system.ping", {"nonce": "permanent"})
            drain(conn, settings, "pytest", ["system.ping"])
            assert _job(conn, a)[0] == "queued"  # backed off for a retry
            assert _job(conn, b)[0] == "failed"
    finally:
        _HANDLERS["system.ping"] = original
