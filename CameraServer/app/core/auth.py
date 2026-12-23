"""User authentication (Supabase JWT) and camera authorization.

* :func:`current_user` — FastAPI dependency: ``Authorization: Bearer <supabase access_token>`` →
  :class:`AuthUser`, or HTTP 401.
* :func:`camera_owner` — dependency for routes with ``{camera_id}`` in the path: 403 unless the user
  owns the camera (``cameras.user_id``) or has the ``admin`` role (``user_roles``).
* :func:`camera_guard` — same check for routes that carry ``camera_id`` in the body/form:
  ``guard.check(data.camera_id)``.

JWT verification picks the key by the token's own header, from a fixed allow-list:

* ``HS256`` → ``SUPABASE_JWT_SECRET`` (legacy shared secret). Rejected if the secret is not set.
* ``RS256``/``ES256``/… → the public key with that ``kid`` from the project's JWKS (cached).
  A JWKS entry of type ``oct`` (symmetric) is refused, so a public key is never used as an HMAC key.
* anything else, including ``none`` → 401.
"""

import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

import jwt
from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.core.config import settings
from app.core.storage import InvalidPathError, validate_camera_id

logger = logging.getLogger(__name__)

ASYMMETRIC_ALGORITHMS = frozenset({
    "RS256", "RS384", "RS512",
    "PS256", "PS384", "PS512",
    "ES256", "ES384", "ES512",
    "EdDSA",
})
JWT_LEEWAY_SECONDS = 10


class AuthError(Exception):
    """Token missing/invalid → HTTP 401."""


class AuthUnavailable(Exception):
    """Key material or the database could not be reached → HTTP 503."""


@dataclass(frozen=True)
class AuthUser:
    id: str
    claims: dict = field(default_factory=dict, compare=False, repr=False)


class SupabaseJWTVerifier:
    def __init__(
        self,
        *,
        audience: str,
        issuer: Optional[str],
        hs256_secret: Optional[str] = None,
        jwks_url: Optional[str] = None,
        jwks_client: Optional[jwt.PyJWKClient] = None,
        leeway: int = JWT_LEEWAY_SECONDS,
    ):
        self.audience = audience
        self.issuer = issuer
        self.hs256_secret = hs256_secret
        self.jwks_url = jwks_url
        self.leeway = leeway
        self._jwks_client = jwks_client
        self._jwks_lock = threading.Lock()

    def _jwks(self) -> jwt.PyJWKClient:
        with self._jwks_lock:
            if self._jwks_client is None:
                if not self.jwks_url:
                    raise AuthError("Asymmetric tokens are not accepted (no JWKS URL)")
                # Caches the key set for 10 min; an unknown kid triggers one refetch (key rotation).
                self._jwks_client = jwt.PyJWKClient(self.jwks_url, cache_jwk_set=True, lifespan=600, timeout=5)
            return self._jwks_client

    def _key_for(self, token: str, alg: str) -> Any:
        if alg == "HS256":
            if not self.hs256_secret:
                raise AuthError("HS256 tokens are not accepted (SUPABASE_JWT_SECRET is not set)")
            return self.hs256_secret
        if alg in ASYMMETRIC_ALGORITHMS:
            try:
                signing_key = self._jwks().get_signing_key_from_jwt(token)
            except jwt.PyJWKClientConnectionError as exc:
                raise AuthUnavailable(f"Cannot fetch JWKS: {exc}") from None
            except jwt.PyJWTError as exc:
                raise AuthError(f"No matching signing key: {exc}") from None
            if signing_key.key_type == "oct":
                raise AuthError("Symmetric key in JWKS refused")
            # The key's own algorithm (from its "alg", or inferred from kty/crv) must match the header.
            if getattr(signing_key, "algorithm_name", alg) != alg:
                raise AuthError("Token algorithm does not match the signing key")
            return signing_key.key
        raise AuthError(f"Unsupported token algorithm: {alg!r}")

    def verify(self, token: str) -> dict:
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError:
            raise AuthError("Malformed token") from None
        alg = header.get("alg")
        if not isinstance(alg, str):
            raise AuthError("Malformed token")
        key = self._key_for(token, alg)
        options: dict = {"require": ["exp", "sub", "aud"]}
        try:
            claims = jwt.decode(
                token,
                key,
                algorithms=[alg],  # alg is from the allow-list above and matches the key type
                audience=self.audience,
                issuer=self.issuer,
                leeway=self.leeway,
                options=options,
            )
        except (jwt.PyJWTError, TypeError, ValueError) as exc:
            # TypeError/ValueError: key material unusable for this algorithm — still the caller's fault.
            raise AuthError(f"Invalid token: {exc}") from None
        if not isinstance(claims.get("sub"), str) or not claims["sub"]:
            raise AuthError("Token has no subject")
        return claims


_verifier: Optional[SupabaseJWTVerifier] = None
_verifier_lock = threading.Lock()


def get_verifier() -> SupabaseJWTVerifier:
    global _verifier
    with _verifier_lock:
        if _verifier is None:
            _verifier = SupabaseJWTVerifier(
                audience=settings.supabase_jwt_audience,
                issuer=settings.jwt_issuer,
                hs256_secret=settings.supabase_jwt_secret,
                jwks_url=settings.jwks_url,
            )
        return _verifier


def set_verifier(verifier: Optional[SupabaseJWTVerifier]) -> None:
    """Replace the process-wide verifier (tests)."""
    global _verifier
    with _verifier_lock:
        _verifier = verifier


def _unauthorized(detail: str = "Not authenticated") -> HTTPException:
    return HTTPException(status_code=401, detail=detail, headers={"WWW-Authenticate": "Bearer"})


def authenticate_bearer(token: str) -> AuthUser:
    """Verify a Supabase access token; raises HTTPException 401/503."""
    try:
        claims = get_verifier().verify(token)
    except AuthError as exc:
        logger.debug("JWT rejected: %s", exc)
        raise _unauthorized("Invalid or expired token") from None
    except AuthUnavailable as exc:
        logger.warning("JWT verification unavailable: %s", exc)
        raise HTTPException(status_code=503, detail="Authentication temporarily unavailable") from None
    return AuthUser(id=claims["sub"], claims=claims)


bearer_scheme = HTTPBearer(auto_error=False, description="Supabase access token")


def current_user(credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme)) -> AuthUser:
    # Sync on purpose: FastAPI runs it in the threadpool, so a JWKS fetch never blocks the event loop.
    if credentials is None or not credentials.credentials:
        raise _unauthorized()
    return authenticate_bearer(credentials.credentials)


# ---------------------------------------------------------------------------
# Camera authorization
# ---------------------------------------------------------------------------

class _TTLCache:
    def __init__(self, ttl: float):
        self.ttl = ttl
        self._data: dict = {}
        self._lock = threading.Lock()

    def get_or_load(self, key, loader: Callable[[], Any]):
        now = time.monotonic()
        with self._lock:
            hit = self._data.get(key)
            if hit is not None and hit[1] > now:
                return hit[0]
        value = loader()  # outside the lock: it does network I/O
        if self.ttl > 0:
            with self._lock:
                if len(self._data) > 10_000:
                    self._data.clear()
                self._data[key] = (value, now + self.ttl)
        return value

    def clear(self):
        with self._lock:
            self._data.clear()


class CameraAccessService:
    """Ownership / admin checks against Supabase, with a short TTL cache.

    ``camera_repo`` needs ``get_owner_id(camera_id)``, ``get_device_token_hash(camera_id)`` and
    ``set_device_token_hash(camera_id, hash)``; ``role_repo`` needs ``is_admin(user_id)``.
    """

    def __init__(self, camera_repo=None, role_repo=None, ttl: Optional[float] = None):
        if camera_repo is None:
            from app.database.repositories.camera_repository import CameraRepository as camera_repo
        if role_repo is None:
            from app.database.repositories.user_role_repository import UserRoleRepository as role_repo
        self.camera_repo = camera_repo
        self.role_repo = role_repo
        ttl = settings.auth_cache_ttl_seconds if ttl is None else ttl
        self._owners = _TTLCache(ttl)
        self._admins = _TTLCache(ttl)

    def _call(self, fn, *args):
        try:
            return fn(*args)
        except Exception as exc:
            logger.warning("Supabase lookup failed: %s", exc)
            raise AuthUnavailable(str(exc)) from None

    def owner_of(self, camera_id: str) -> Optional[str]:
        return self._owners.get_or_load(camera_id, lambda: self._call(self.camera_repo.get_owner_id, camera_id))

    def is_admin(self, user_id: str) -> bool:
        return bool(self._admins.get_or_load(user_id, lambda: self._call(self.role_repo.is_admin, user_id)))

    def can_access(self, user: AuthUser, camera_id: str) -> bool:
        owner = self.owner_of(camera_id)
        if owner is not None and owner == user.id:
            return True
        # Unknown camera and someone else's camera look the same to non-admins (no existence oracle).
        return self.is_admin(user.id)

    def authorize(self, user: AuthUser, camera_id: str) -> str:
        """Return ``camera_id`` or raise HTTPException 400 (not a UUID) / 403 / 503."""
        try:
            validate_camera_id(camera_id)
        except InvalidPathError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        try:
            allowed = self.can_access(user, camera_id)
        except AuthUnavailable:
            raise HTTPException(status_code=503, detail="Camera lookup temporarily unavailable") from None
        if not allowed:
            raise HTTPException(status_code=403, detail="Not allowed for this camera")
        return camera_id

    def verify_device_token(self, camera_id: str, token: Optional[str]) -> bool:
        """True if ``token`` is the current device token of ``camera_id`` (never cached)."""
        from app.core.tokens import device_token_matches

        try:
            validate_camera_id(camera_id)
        except InvalidPathError:
            return False
        if not token:
            return False
        stored = self._call(self.camera_repo.get_device_token_hash, camera_id)
        return device_token_matches(token, stored)

    def rotate_device_token(self, camera_id: str) -> str:
        from app.core.tokens import generate_device_token, hash_device_token

        token = generate_device_token()
        if not self._call(self.camera_repo.set_device_token_hash, camera_id, hash_device_token(token)):
            raise HTTPException(status_code=404, detail="Camera not found")
        return token


def get_camera_access(request: Request) -> CameraAccessService:
    return request.app.state.camera_access


def camera_owner(
    camera_id: str,
    user: AuthUser = Depends(current_user),
    access: CameraAccessService = Depends(get_camera_access),
) -> str:
    """Path-parameter routes: returns the authorized ``camera_id``."""
    return access.authorize(user, camera_id)


@dataclass(frozen=True)
class CameraGuard:
    user: AuthUser
    access: CameraAccessService

    def check(self, camera_id: Optional[str]) -> str:
        if camera_id is None:
            raise HTTPException(status_code=400, detail="camera_id is required")
        return self.access.authorize(self.user, camera_id)


def camera_guard(
    user: AuthUser = Depends(current_user),
    access: CameraAccessService = Depends(get_camera_access),
) -> CameraGuard:
    """Body/form routes: call ``guard.check(camera_id)`` once the body is parsed."""
    return CameraGuard(user=user, access=access)
