import socket

from clipping_contracts.models import SystemPingPayload, SystemPingResult

from .. import __version__
from . import JobContext, handler


@handler("system.ping")
def ping(payload: SystemPingPayload, ctx: JobContext) -> SystemPingResult:
    """Echo the nonce back. CI uses this to prove web -> queue -> media -> queue -> web works."""
    return SystemPingResult(
        nonce=payload.nonce, worker=ctx.worker_id or socket.gethostname(), service_version=__version__
    )
