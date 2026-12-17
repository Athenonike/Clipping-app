"""Job worker: claims jobs from Postgres, runs the registered handler, records the outcome.

    media-worker            run forever
    media-worker --once     process whatever is ready now, then exit (used by CI)

Wakes on NOTIFY 'jobs' (sent by enqueue_job) and also polls every WORKER_POLL_SECONDS.
Run more processes for more throughput; claiming uses SKIP LOCKED.
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import socket
import threading
import time
import traceback
from typing import Any

import psycopg
from clipping_contracts import JOB_REGISTRY
from pydantic import BaseModel, ValidationError

from . import queue
from .config import Settings, get_settings
from .handlers import JobContext, PermanentError, get_handler, registered_types

log = logging.getLogger("media.worker")


class _Heartbeat:
    """Extends the job's lease from a side thread while a long handler runs."""

    def __init__(self, dsn: str, job: queue.ClaimedJob, worker_id: str, lease_seconds: int) -> None:
        self._dsn, self._job, self._worker, self._lease = dsn, job, worker_id, lease_seconds
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def __enter__(self) -> _Heartbeat:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._stop.set()
        self._thread.join(timeout=5)

    def beat(self) -> bool:
        with psycopg.connect(self._dsn) as conn:
            return queue.heartbeat(conn, self._job.id, self._worker, self._lease)

    def _run(self) -> None:
        interval = max(self._lease / 3, 1)
        while not self._stop.wait(interval):
            try:
                self.beat()
            except Exception:  # noqa: BLE001
                log.warning("heartbeat failed for job %s", self._job.id, exc_info=True)


def run_job(conn: psycopg.Connection[Any], job: queue.ClaimedJob, settings: Settings, worker_id: str) -> str:
    """Run one claimed job and record success or failure. Returns the final status."""
    fn = get_handler(job.type)
    spec = JOB_REGISTRY.get(job.type)
    if fn is None or spec is None:
        queue.fail(conn, job.id, worker_id, f"no handler for {job.type}", retryable=False)
        return "failed"
    try:
        payload = spec.payload.model_validate(job.payload)
    except ValidationError as exc:
        queue.fail(conn, job.id, worker_id, f"invalid payload: {exc}", retryable=False)
        return "failed"

    with _Heartbeat(settings.database_url, job, worker_id, settings.worker_lease_seconds) as hb:
        ctx = JobContext(
            job_id=job.id,
            org_id=job.org_id,
            attempt=job.attempts,
            worker_id=worker_id,
            conn=conn,
            heartbeat=hb.beat,
        )
        try:
            out = fn(payload, ctx)
            conn.commit()
        except PermanentError as exc:
            conn.rollback()
            queue.fail(conn, job.id, worker_id, f"{type(exc).__name__}: {exc}", retryable=False)
            return "failed"
        except Exception as exc:  # noqa: BLE001
            conn.rollback()
            log.exception("job %s (%s) failed", job.id, job.type)
            status = queue.fail(
                conn, job.id, worker_id, f"{type(exc).__name__}: {exc}\n{traceback.format_exc(limit=5)}"
            )
            return status or "failed"

    result: dict[str, Any] | None = out.model_dump(mode="json") if isinstance(out, BaseModel) else out
    if spec.result is not None:
        result = spec.result.model_validate(result).model_dump(mode="json")
    queue.complete(conn, job.id, worker_id, result)
    return "succeeded"


def drain(conn: psycopg.Connection[Any], settings: Settings, worker_id: str, types: list[str]) -> int:
    """Process jobs until none are ready. Returns how many ran."""
    n = 0
    while True:
        jobs = queue.claim(conn, worker_id, types, limit=1, lease_seconds=settings.worker_lease_seconds)
        if not jobs:
            return n
        for job in jobs:
            status = run_job(conn, job, settings, worker_id)
            log.info("job %s %s -> %s", job.id, job.type, status)
            n += 1


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="media-worker")
    parser.add_argument("--once", action="store_true", help="process ready jobs, then exit")
    parser.add_argument(
        "--types", nargs="*", help="only these job types (default: every type with a handler)"
    )
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s %(message)s"
    )

    settings = get_settings()
    worker_id = settings.worker_id or f"media@{socket.gethostname()}:{os.getpid()}"
    types = args.types or registered_types()
    unknown = sorted(set(types) - set(registered_types()))
    if unknown:
        parser.error(f"no handler for: {', '.join(unknown)}")
    log.info("worker %s handling %s", worker_id, ", ".join(types))

    stopping = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stopping.set())
    signal.signal(signal.SIGINT, lambda *_: stopping.set())

    with psycopg.connect(settings.database_url) as conn:
        if args.once:
            drain(conn, settings, worker_id, types)
            return
        with psycopg.connect(settings.database_url, autocommit=True) as listen_conn:
            listen_conn.execute("listen jobs")
            while not stopping.is_set():
                try:
                    drain(conn, settings, worker_id, types)
                except psycopg.OperationalError:
                    log.exception("database error; retrying in 5s")
                    time.sleep(5)
                    continue
                for _ in listen_conn.notifies(timeout=settings.worker_poll_seconds, stop_after=1):
                    pass
    log.info("worker %s stopped", worker_id)


if __name__ == "__main__":
    main()
