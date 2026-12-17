"""Job handler registry.

A handler is a function `(payload, ctx) -> result | None`, registered for one job type from
packages/contracts/schemas/jobs.registry.json:

    @handler("ingest.video")
    def ingest(payload: IngestVideoPayload, ctx: JobContext) -> None: ...

The worker validates the payload with the type's Pydantic model before calling the handler,
and validates the result if the registry names a result model. The worker only claims job
types that have a handler, so a type can be registered in contracts before its handler exists.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, TypeVar
from uuid import UUID

from clipping_contracts import JOB_REGISTRY
from psycopg import Connection
from pydantic import BaseModel


class PermanentError(Exception):
    """Raise from a handler when retrying cannot help (bad input, missing row). The job goes to 'failed'."""


@dataclass
class JobContext:
    job_id: UUID
    org_id: UUID | None
    attempt: int
    worker_id: str
    conn: Connection[Any]
    heartbeat: Callable[[], bool]


Handler = Callable[[Any, JobContext], BaseModel | dict[str, Any] | None]
_HANDLERS: dict[str, Handler] = {}
F = TypeVar("F", bound=Handler)


def handler(job_type: str) -> Callable[[F], F]:
    if job_type not in JOB_REGISTRY:
        raise ValueError(f"{job_type} is not in packages/contracts/schemas/jobs.registry.json")
    if JOB_REGISTRY[job_type].handler != "media":
        raise ValueError(f"{job_type} is not handled by the media service")

    def register(fn: F) -> F:
        if job_type in _HANDLERS:
            raise ValueError(f"duplicate handler for {job_type}")
        _HANDLERS[job_type] = fn
        return fn

    return register


def get_handler(job_type: str) -> Handler | None:
    return _HANDLERS.get(job_type)


def registered_types() -> list[str]:
    return sorted(_HANDLERS)


# Import handler modules so they register themselves. Add new modules here.
from ..experiments import jobs as _experiment_jobs  # noqa: E402,F401
from ..outcomes import jobs as _outcome_jobs  # noqa: E402,F401
from . import briefs, corpus, features, ingest, moments, render, system, vetting  # noqa: E402,F401
