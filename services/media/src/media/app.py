"""HTTP API of the media service. Heavy work runs in the worker (media.worker), not here."""

from typing import Any

import psycopg
from fastapi import FastAPI, HTTPException

from . import __version__
from .config import get_settings
from .handlers import registered_types

app = FastAPI(title="clipping-media", version=__version__)


@app.get("/health")
def health() -> dict[str, Any]:
    """Liveness: the process is up."""
    return {"status": "ok", "service": "media", "version": __version__}


@app.get("/ready")
def ready() -> dict[str, Any]:
    """Readiness: the database is reachable."""
    try:
        with psycopg.connect(get_settings().database_url, connect_timeout=3) as conn:
            conn.execute("select 1")
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=503, detail=f"database unavailable: {type(exc).__name__}") from exc
    return {"status": "ready", "job_types": registered_types()}


def main() -> None:
    import os

    import uvicorn

    uvicorn.run("media.app:app", host="0.0.0.0", port=int(os.environ.get("PORT", "8000")))  # noqa: S104
