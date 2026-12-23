"""Server-issued tokens: short-lived stream/playback tokens and per-camera device tokens.

Three identities exist in the system (see CLAUDE.md, "Auth model"):

* **User** — Supabase access token (JWT), verified in :mod:`app.core.auth`.
* **Viewer** — ``<img>``/``<video>`` (scopes ``stream``, ``playback``, ``snapshot``) cannot send an ``Authorization`` header, so the website trades
  its JWT for a short-lived token bound to one camera and passes it as ``?token=``. The token is
  HMAC-signed (HS256 with :data:`STREAM_TOKEN_SECRET`, never the Supabase secret) and stateless.
* **Device** — a camera client pushes frames with a random 32-byte token; the DB stores only its
  SHA-256 (high-entropy secret, so a fast hash is enough).
"""

import hashlib
import hmac
import logging
import secrets
import time
from dataclasses import dataclass
from typing import Literal, Optional

import jwt

from app.core.config import settings

logger = logging.getLogger(__name__)

Scope = Literal["stream", "playback", "snapshot"]

_AUDIENCE = {"stream": "camera-ai:stream", "playback": "camera-ai:playback", "snapshot": "camera-ai:snapshot"}
_ALGORITHM = "HS256"

if settings.stream_token_secret:
    _SECRET = settings.stream_token_secret
else:
    _SECRET = secrets.token_urlsafe(48)
    logger.info("STREAM_TOKEN_SECRET not set: using a random per-process key (tokens die on restart)")


class TokenError(Exception):
    """A stream/playback token is missing, malformed, expired or signed with another key."""


class WrongCameraError(TokenError):
    """The token is valid but was issued for another camera."""


@dataclass(frozen=True)
class ViewerToken:
    camera_id: str
    user_id: str
    token_id: str
    expires_at: int


def _ttl(scope: Scope) -> int:
    if scope == "stream":
        return settings.stream_token_ttl_seconds
    if scope == "snapshot":
        return settings.snapshot_token_ttl_seconds
    return settings.playback_token_ttl_seconds


def issue_viewer_token(scope: Scope, camera_id: str, user_id: str, ttl: Optional[int] = None) -> tuple[str, int]:
    """Return ``(token, ttl_seconds)`` for ``user_id`` to view ``camera_id``."""
    ttl = _ttl(scope) if ttl is None else ttl
    now = int(time.time())
    payload = {
        "aud": _AUDIENCE[scope],
        "sub": user_id,
        "cam": camera_id,
        "iat": now,
        "exp": now + ttl,
        "jti": secrets.token_urlsafe(12),
    }
    return jwt.encode(payload, _SECRET, algorithm=_ALGORITHM), ttl


def verify_viewer_token(
    token: Optional[str], scope: Scope, camera_id: Optional[str] = None, *, verify_exp: bool = True
) -> ViewerToken:
    """Check signature, scope (audience), expiry and, if given, that it was issued for ``camera_id``.

    Raises :class:`WrongCameraError` for a valid token of another camera, :class:`TokenError` otherwise.
    """
    if not token:
        raise TokenError("Missing token")
    try:
        claims = jwt.decode(
            token,
            _SECRET,
            algorithms=[_ALGORITHM],  # fixed list: "none" and asymmetric algs are rejected
            audience=_AUDIENCE[scope],
            options={"require": ["exp", "iat", "sub", "cam", "jti"], "verify_exp": verify_exp},
        )
    except jwt.PyJWTError as exc:
        raise TokenError(f"Invalid token: {exc}") from None
    cam = claims.get("cam")
    if not isinstance(cam, str) or not isinstance(claims.get("sub"), str):
        raise TokenError("Invalid token claims")
    if camera_id is not None and not hmac.compare_digest(cam.encode(), camera_id.encode()):
        raise WrongCameraError("Token was issued for another camera")
    return ViewerToken(camera_id=cam, user_id=claims["sub"], token_id=str(claims["jti"]), expires_at=int(claims["exp"]))


# ---------------------------------------------------------------------------
# Device tokens
# ---------------------------------------------------------------------------

def generate_device_token() -> str:
    """32 random bytes, URL-safe base64 (43 chars). Shown to the owner once, never stored."""
    return secrets.token_urlsafe(32)


def hash_device_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def device_token_matches(token: Optional[str], stored_hash: Optional[str]) -> bool:
    if not token or not stored_hash:
        return False
    return hmac.compare_digest(hash_device_token(token), stored_hash.strip().lower())
