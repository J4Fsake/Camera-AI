"""Shared auth test helpers: self-signed Supabase-like JWTs and fake repositories."""

import time

import jwt

from app.core.auth import CameraAccessService, SupabaseJWTVerifier, set_verifier
from app.core.tokens import hash_device_token

JWT_SECRET = "test-supabase-jwt-secret-0123456789abcdef"
ISSUER = "http://localhost:54321/auth/v1"
AUDIENCE = "authenticated"

USER_A = "11111111-1111-4111-8111-111111111111"
USER_B = "22222222-2222-4222-8222-222222222222"
ADMIN = "33333333-3333-4333-8333-333333333333"
CAM_A = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
CAM_B = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
DEVICE_TOKEN_A = "device-token-for-camera-a-0123456789abcdef"


def claims(sub: str, **overrides) -> dict:
    now = int(time.time())
    data = {"sub": sub, "aud": AUDIENCE, "iss": ISSUER, "role": "authenticated", "iat": now, "exp": now + 300}
    data.update(overrides)
    return {k: v for k, v in data.items() if v is not None}


def hs256_token(sub: str, secret: str = JWT_SECRET, headers: dict | None = None, **overrides) -> str:
    return jwt.encode(claims(sub, **overrides), secret, algorithm="HS256", headers=headers)


def bearer(sub: str, **overrides) -> dict:
    return {"Authorization": f"Bearer {hs256_token(sub, **overrides)}"}


def install_hs256_verifier() -> SupabaseJWTVerifier:
    verifier = SupabaseJWTVerifier(audience=AUDIENCE, issuer=ISSUER, hs256_secret=JWT_SECRET, jwks_url=None)
    set_verifier(verifier)
    return verifier


class FakeCameraRepo:
    def __init__(self, owners=None, device_hashes=None):
        self.owners = dict(owners if owners is not None else {CAM_A: USER_A, CAM_B: USER_B})
        self.device_hashes = dict(
            device_hashes if device_hashes is not None else {CAM_A: hash_device_token(DEVICE_TOKEN_A)}
        )
        self.owner_calls = 0

    def get_owner_id(self, camera_id):
        self.owner_calls += 1
        return self.owners.get(camera_id)

    def get_device_token_hash(self, camera_id):
        return self.device_hashes.get(camera_id)

    def set_device_token_hash(self, camera_id, token_hash):
        if camera_id not in self.owners:
            return False
        self.device_hashes[camera_id] = token_hash
        return True


class FakeRoleRepo:
    def __init__(self, admins=(ADMIN,)):
        self.admins = set(admins)

    def is_admin(self, user_id):
        return user_id in self.admins


def fake_access(owners=None, device_hashes=None, admins=(ADMIN,), ttl=30.0) -> CameraAccessService:
    return CameraAccessService(FakeCameraRepo(owners, device_hashes), FakeRoleRepo(admins), ttl=ttl)
