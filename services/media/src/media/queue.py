"""Thin wrapper over the SQL job-queue functions in packages/db (migration *_jobs.sql)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from psycopg import Connection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb


@dataclass(frozen=True)
class ClaimedJob:
    id: UUID
    type: str
    org_id: UUID | None
    payload: dict[str, Any]
    attempts: int
    max_attempts: int
    run_at: datetime


def claim(
    conn: Connection[Any], worker: str, types: list[str], limit: int = 1, lease_seconds: int = 300
) -> list[ClaimedJob]:
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            "select id, type, org_id, payload, attempts, max_attempts, run_at"
            " from public.claim_jobs(%s, %s, %s, %s)",
            (worker, types, limit, lease_seconds),
        )
        rows = cur.fetchall()
    conn.commit()
    return [ClaimedJob(**r) for r in rows]


def complete(conn: Connection[Any], job_id: UUID, worker: str, result: dict[str, Any] | None) -> bool:
    row = conn.execute(
        "select public.complete_job(%s, %s, %s)",
        (job_id, worker, Jsonb(result) if result is not None else None),
    ).fetchone()
    conn.commit()
    return bool(row and row[0])


def fail(conn: Connection[Any], job_id: UUID, worker: str, error: str, retryable: bool = True) -> str | None:
    row = conn.execute(
        "select public.fail_job(%s, %s, %s, %s)", (job_id, worker, error, retryable)
    ).fetchone()
    conn.commit()
    return str(row[0]) if row and row[0] is not None else None


def heartbeat(conn: Connection[Any], job_id: UUID, worker: str, lease_seconds: int = 300) -> bool:
    row = conn.execute("select public.heartbeat_job(%s, %s, %s)", (job_id, worker, lease_seconds)).fetchone()
    conn.commit()
    return bool(row and row[0])
