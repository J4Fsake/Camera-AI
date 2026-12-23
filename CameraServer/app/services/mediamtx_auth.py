"""Allow/deny decisions for MediaMTX's HTTP auth hook (``authMethod: http``, P2-1).

MediaMTX POSTs one JSON body per action a client wants to perform
(``{user, password, token, ip, action, path, protocol, id, query}``) and allows it iff the answer is
2xx. This module is the decision table; :mod:`app.api.mediamtx_routes` only adapts HTTP to it.

=========  ==========================================  ==========================================
action     credential                                  allowed when
=========  ==========================================  ==========================================
publish    device token (password or ``token``)        token hash matches ``cam/<id>``'s row
read       stream token (P0-4, scope ``stream``)       token valid, not expired, issued for <id>
playback   playback token (scope ``playback``)         token valid, not expired, issued for <id>
read,      internal user + password                    any ``cam/<id>`` path (never publish)
playback,
api
metrics    none                                        ``MEDIAMTX_METRICS_ANONYMOUS`` (default on),
                                                       else the internal credential
other      —                                           never (pprof, ui, unknown actions)
=========  ==========================================  ==========================================

RTSP clients send credentials only after a 401 challenge, so a request without any credential is
answered 401 (MediaMTX then challenges the client); a wrong credential is 401 too, a valid
credential that does not cover the path/action is 403. Lookups that cannot reach the database are
503 (denied, the client retries). Credentials are compared in constant time and never logged.
"""

import hmac
import logging
import re
from dataclasses import dataclass
from typing import Optional
from urllib.parse import parse_qs

from app.core.auth import AuthUnavailable
from app.core.tokens import TokenError, WrongCameraError, verify_viewer_token

logger = logging.getLogger(__name__)

# MediaMTX path of a camera: cam/<uuid>. Anything else is not served (the config only declares it).
_CAMERA_PATH = re.compile(
    r"^cam/([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})$"
)

INTERNAL_ACTIONS = frozenset({"read", "playback", "api", "metrics"})


@dataclass(frozen=True)
class HookRequest:
    action: str = ""
    path: str = ""
    user: str = ""
    password: str = ""
    token: str = ""
    ip: str = ""
    protocol: str = ""
    query: str = ""      # raw query string of the request (``<video src=".../get?...&token=...">`` carries the token here)


@dataclass(frozen=True)
class Decision:
    status: int          # 200 allow; 400/401/403/503 deny
    reason: str          # short, credential-free (logged)
    camera_id: Optional[str] = None
    identity: str = ""   # device | viewer | internal | anonymous

    @property
    def allowed(self) -> bool:
        return 200 <= self.status < 300


def camera_id_from_path(path: str) -> Optional[str]:
    match = _CAMERA_PATH.match(path or "")
    return match.group(1).lower() if match else None


def _query_token(query: str) -> str:
    """``token`` from a raw query string ('' if absent)."""
    if not query:
        return ""
    values = parse_qs(query, keep_blank_values=False).get("token")
    return values[0] if values else ""


def _secret_equal(given: Optional[str], expected: Optional[str]) -> bool:
    if not given or not expected:
        return False
    return hmac.compare_digest(given.encode("utf-8"), expected.encode("utf-8"))


class MediaMTXAuthorizer:
    """``access`` needs ``verify_device_token(camera_id, token) -> bool`` (may raise AuthUnavailable)."""

    def __init__(self, access, *, internal_user: str, internal_password: Optional[str], metrics_anonymous: bool):
        self.access = access
        self.internal_user = internal_user
        self.internal_password = internal_password
        self.metrics_anonymous = metrics_anonymous

    def _is_internal(self, req: HookRequest) -> bool:
        if not self.internal_password:
            return False
        # Evaluate both compares (no short-circuit on the user name).
        user_ok = _secret_equal(req.user, self.internal_user)
        pass_ok = _secret_equal(req.password, self.internal_password)
        return user_ok and pass_ok

    def decide(self, req: HookRequest) -> Decision:
        action = (req.action or "").lower()
        # Bearer header (WHIP/WHEP/HLS/playback) arrives as `token`; RTSP/basic auth as `password`.
        secret = req.token or req.password
        if not secret and action in ("read", "playback"):
            # Browsers cannot send an Authorization header from <video>/<img>: the viewer token may
            # ride in the URL (P2-5). Never for publish: a device token must not end up in a URL log.
            secret = _query_token(req.query)

        if action == "metrics":
            if self.metrics_anonymous or self._is_internal(req):
                return Decision(200, "metrics", identity="internal" if self._is_internal(req) else "anonymous")
            return Decision(401 if not secret else 403, "metrics needs the internal credential")

        if action not in ("publish", "read", "playback", "api"):
            return Decision(403, f"action {action or '<empty>'!r} not allowed")

        internal = self._is_internal(req)
        if action == "api":
            if internal:
                return Decision(200, "api", identity="internal")
            return Decision(401 if not secret else 403, "api needs the internal credential")

        camera_id = camera_id_from_path(req.path)
        if camera_id is None:
            return Decision(403, "path is not cam/<camera uuid>")
        if not secret:
            return Decision(401, "no credential", camera_id)

        if internal:
            if action in INTERNAL_ACTIONS:
                return Decision(200, f"internal {action}", camera_id, "internal")
            return Decision(403, "internal credential cannot publish", camera_id)

        if action == "publish":
            try:
                ok = self.access.verify_device_token(camera_id, secret)
            except AuthUnavailable:
                return Decision(503, "device token lookup unavailable", camera_id)
            if ok:
                return Decision(200, "device publish", camera_id, "device")
            return Decision(401, "bad device token", camera_id)

        scope = "stream" if action == "read" else "playback"
        try:
            verify_viewer_token(secret, scope, camera_id)
        except WrongCameraError:
            return Decision(403, f"{scope} token issued for another camera", camera_id)
        except TokenError:
            return Decision(401, f"bad or expired {scope} token", camera_id)
        return Decision(200, f"viewer {action}", camera_id, "viewer")
