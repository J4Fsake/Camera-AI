"""MediaMTX HTTP auth hook (P2-1): ``POST /internal/mediamtx/auth``.

Only MediaMTX should call this route. With ``MEDIAMTX_HOOK_SECRET`` set, the caller must send it as
the Basic-auth password (MediaMTX does that when the secret is in ``authHTTPAddress``:
``http://mediamtx:<secret>@api:8000/internal/mediamtx/auth``); without it, only callers on
loopback / private networks are answered. The decision itself lives in
:mod:`app.services.mediamtx_auth`.

The body carries the client's credentials (device token, stream token, internal password): never log
the body or any of those fields.
"""

import base64
import binascii
import hmac
import ipaddress
import logging
from typing import Optional

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from app.core.config import settings
from app.services.mediamtx_auth import HookRequest, MediaMTXAuthorizer

logger = logging.getLogger(__name__)

router = APIRouter(tags=["Internal"], include_in_schema=False)

_FIELDS = ("action", "path", "user", "password", "token", "ip", "protocol", "query")


def _basic_password(header: str) -> Optional[str]:
    scheme, _, value = header.partition(" ")
    if scheme.lower() != "basic" or not value:
        return None
    try:
        decoded = base64.b64decode(value.strip(), validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError):
        return None
    return decoded.partition(":")[2]


def _is_private(host: Optional[str]) -> bool:
    if not host:
        return False
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return host == "testclient"  # Starlette's in-process TestClient
    return addr.is_loopback or addr.is_private


def caller_allowed(request: Request) -> bool:
    secret = settings.mediamtx_hook_secret
    if secret:
        given = _basic_password(request.headers.get("authorization", "")) or ""
        return hmac.compare_digest(given.encode("utf-8"), secret.encode("utf-8"))
    return _is_private(request.client.host if request.client else None)


def get_authorizer(request: Request) -> MediaMTXAuthorizer:
    authorizer = getattr(request.app.state, "mediamtx_authorizer", None)
    if authorizer is None:
        authorizer = MediaMTXAuthorizer(
            request.app.state.camera_access,
            internal_user=settings.mediamtx_internal_user,
            internal_password=settings.mediamtx_internal_password,
            metrics_anonymous=settings.mediamtx_metrics_anonymous,
        )
        request.app.state.mediamtx_authorizer = authorizer
    return authorizer


@router.post("/internal/mediamtx/auth")
async def mediamtx_auth(request: Request):
    if not caller_allowed(request):
        logger.warning("MediaMTX auth hook: refused caller %s", request.client.host if request.client else "?")
        return JSONResponse({"detail": "forbidden"}, status_code=403)
    try:
        body = await request.json()
    except ValueError:
        body = None
    if not isinstance(body, dict):
        return JSONResponse({"detail": "invalid body"}, status_code=400)
    req = HookRequest(**{name: str(body.get(name) or "") for name in _FIELDS})

    # verify_device_token queries Supabase: keep it off the event loop.
    decision = await run_in_threadpool(get_authorizer(request).decide, req)
    if decision.allowed:
        # Prometheus scrapes every few seconds and the worker polls the API: keep those quiet.
        log = logger.debug if req.action in ("metrics", "api") else logger.info
    else:
        # RTSP clients always try once without credentials before the 401 challenge.
        log = logger.debug if decision.reason == "no credential" else logger.warning
    # Credential-free fields only (SEC-9: no tokens in logs).
    log("MediaMTX %s %s via %s from %s: %s (%s)", req.action, req.path or "-", req.protocol or "-",
        req.ip or "-", "allow" if decision.allowed else f"deny {decision.status}", decision.reason)
    if decision.allowed:
        return JSONResponse({}, status_code=200)
    return JSONResponse({"detail": decision.reason}, status_code=decision.status)
