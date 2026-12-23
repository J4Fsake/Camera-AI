"""P0-4: user JWT verification, stream/playback/device tokens, camera ownership, and auth on every route."""

import base64
import json

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from fastapi import HTTPException
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.core import tokens
from app.services.frame_hub import FrameHub
from app.core.auth import (
    AuthError,
    AuthUnavailable,
    AuthUser,
    CameraAccessService,
    SupabaseJWTVerifier,
)
from auth_helpers import (
    ADMIN,
    AUDIENCE,
    CAM_A,
    CAM_B,
    DEVICE_TOKEN_A,
    ISSUER,
    JWT_SECRET,
    USER_A,
    USER_B,
    FakeCameraRepo,
    FakeRoleRepo,
    bearer,
    claims,
    fake_access,
    hs256_token,
    install_hs256_verifier,
)


# =============================================================== JWT verification

def hs_verifier(secret=JWT_SECRET):
    return SupabaseJWTVerifier(audience=AUDIENCE, issuer=ISSUER, hs256_secret=secret, jwks_url=None)


def test_hs256_valid():
    assert hs_verifier().verify(hs256_token(USER_A))["sub"] == USER_A


@pytest.mark.parametrize("token_factory", [
    lambda: hs256_token(USER_A, secret="another-secret-another-secret-xx"),
    lambda: hs256_token(USER_A, exp=1),                                   # expired
    lambda: hs256_token(USER_A, aud="anon"),                              # wrong audience
    lambda: hs256_token(USER_A, aud=None),                                # no audience
    lambda: hs256_token(USER_A, iss="https://evil.example/auth/v1"),     # wrong issuer
    lambda: hs256_token(None),                                            # no subject
    lambda: hs256_token(""),
    lambda: hs256_token(USER_A, exp=None),                                # no expiry
    lambda: "not-a-jwt",
    lambda: "",
])
def test_hs256_rejected(token_factory):
    with pytest.raises(AuthError):
        hs_verifier().verify(token_factory())


def _unsigned(payload: dict, header: dict) -> str:
    enc = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()  # noqa: E731
    return f"{enc(header)}.{enc(payload)}."


def test_alg_none_rejected():
    token = _unsigned(claims(USER_A), {"alg": "none", "typ": "JWT"})
    with pytest.raises(AuthError):
        hs_verifier().verify(token)


def test_hs256_rejected_without_secret():
    with pytest.raises(AuthError):
        hs_verifier(secret=None).verify(hs256_token(USER_A))


@pytest.mark.parametrize("alg", ["HS384", "HS512"])
def test_other_hmac_algs_rejected(alg):
    token = jwt.encode(claims(USER_A), JWT_SECRET * 2, algorithm=alg)
    with pytest.raises(AuthError):
        hs_verifier().verify(token)


# ---------------------------------------------------------------- JWKS (asymmetric)

class StubJWKSClient(jwt.PyJWKClient):
    """PyJWKClient that serves a fixed key set instead of fetching it."""

    def __init__(self, jwks: dict, fail: bool = False):
        super().__init__("https://stub.invalid/auth/v1/.well-known/jwks.json", cache_jwk_set=False)
        self._stub = jwks
        self._fail = fail

    def fetch_data(self):
        if self._fail:
            raise jwt.PyJWKClientConnectionError("network down")
        return self._stub


def _rsa():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    jwk.update({"kid": "rsa-1", "alg": "RS256", "use": "sig"})
    return key, jwk


def _ec():
    key = ec.generate_private_key(ec.SECP256R1())
    jwk = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(key.public_key()))
    jwk.update({"kid": "ec-1", "alg": "ES256", "use": "sig"})
    return key, jwk


@pytest.fixture(scope="module")
def keys():
    rsa_key, rsa_jwk = _rsa()
    ec_key, ec_jwk = _ec()
    return {"rsa": rsa_key, "ec": ec_key, "jwks": {"keys": [rsa_jwk, ec_jwk]}}


def jwks_verifier(jwks, hs256_secret=None, fail=False):
    return SupabaseJWTVerifier(
        audience=AUDIENCE, issuer=ISSUER, hs256_secret=hs256_secret, jwks_client=StubJWKSClient(jwks, fail)
    )


def test_rs256_and_es256_valid(keys):
    v = jwks_verifier(keys["jwks"])
    rs = jwt.encode(claims(USER_A), keys["rsa"], algorithm="RS256", headers={"kid": "rsa-1"})
    es = jwt.encode(claims(USER_B), keys["ec"], algorithm="ES256", headers={"kid": "ec-1"})
    assert v.verify(rs)["sub"] == USER_A
    assert v.verify(es)["sub"] == USER_B


def test_hs256_and_jwks_side_by_side(keys):
    v = jwks_verifier(keys["jwks"], hs256_secret=JWT_SECRET)
    assert v.verify(hs256_token(USER_A))["sub"] == USER_A
    rs = jwt.encode(claims(USER_B), keys["rsa"], algorithm="RS256", headers={"kid": "rsa-1"})
    assert v.verify(rs)["sub"] == USER_B


def test_asymmetric_rejections(keys):
    v = jwks_verifier(keys["jwks"])
    other_key, _ = _rsa()
    cases = [
        jwt.encode(claims(USER_A), other_key, algorithm="RS256", headers={"kid": "rsa-1"}),   # wrong key
        jwt.encode(claims(USER_A), keys["rsa"], algorithm="RS256", headers={"kid": "nope"}),  # unknown kid
        jwt.encode(claims(USER_A), keys["rsa"], algorithm="RS256"),                           # no kid
        jwt.encode(claims(USER_A, exp=1), keys["rsa"], algorithm="RS256", headers={"kid": "rsa-1"}),
        jwt.encode(claims(USER_A, aud="anon"), keys["rsa"], algorithm="RS256", headers={"kid": "rsa-1"}),
        # RS256 header but the kid points at the EC key
        jwt.encode(claims(USER_A), keys["rsa"], algorithm="RS256", headers={"kid": "ec-1"}),
    ]
    for token in cases:
        with pytest.raises(AuthError):
            v.verify(token)


def test_alg_confusion_hs256_with_public_key(keys):
    """Classic attack: sign HS256 using the server's *public* key as the HMAC secret."""
    pem = keys["rsa"].public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    header = {"alg": "HS256", "typ": "JWT", "kid": "rsa-1"}
    import hashlib
    import hmac as _hmac

    enc = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=")  # noqa: E731
    signing_input = enc(json.dumps(header).encode()) + b"." + enc(json.dumps(claims(USER_A)).encode())
    sig = enc(_hmac.new(pem, signing_input, hashlib.sha256).digest())
    forged = (signing_input + b"." + sig).decode()

    with pytest.raises(AuthError):
        jwks_verifier(keys["jwks"]).verify(forged)                         # no HS secret → refused
    with pytest.raises(AuthError):
        jwks_verifier(keys["jwks"], hs256_secret=JWT_SECRET).verify(forged)  # only the real secret works


def test_symmetric_key_in_jwks_refused():
    secret = b"0123456789abcdef0123456789abcdef"
    jwks = {"keys": [{"kty": "oct", "kid": "oct-1", "k": base64.urlsafe_b64encode(secret).rstrip(b"=").decode()}]}
    forged = _unsigned(claims(USER_A), {"alg": "RS256", "kid": "oct-1"})
    with pytest.raises(AuthError):
        jwks_verifier(jwks).verify(forged)


def test_jwks_unreachable_is_unavailable(keys):
    token = jwt.encode(claims(USER_A), keys["rsa"], algorithm="RS256", headers={"kid": "rsa-1"})
    with pytest.raises(AuthUnavailable):
        jwks_verifier(keys["jwks"], fail=True).verify(token)


# =============================================================== stream / playback tokens

def test_stream_token_roundtrip():
    token, ttl = tokens.issue_viewer_token("stream", CAM_A, USER_A)
    assert ttl == 60
    v = tokens.verify_viewer_token(token, "stream", CAM_A)
    assert (v.camera_id, v.user_id) == (CAM_A, USER_A)


def test_stream_token_wrong_camera():
    token, _ = tokens.issue_viewer_token("stream", CAM_A, USER_A)
    with pytest.raises(tokens.WrongCameraError):
        tokens.verify_viewer_token(token, "stream", CAM_B)


def test_stream_token_expired():
    token, _ = tokens.issue_viewer_token("stream", CAM_A, USER_A, ttl=-5)
    with pytest.raises(tokens.TokenError):
        tokens.verify_viewer_token(token, "stream", CAM_A)
    # /close_stream accepts an expired (but genuine) token
    assert tokens.verify_viewer_token(token, "stream", verify_exp=False).user_id == USER_A


def test_stream_token_tampered():
    token, _ = tokens.issue_viewer_token("stream", CAM_A, USER_A)
    header, payload, sig = token.split(".")
    data = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    data["cam"] = CAM_B
    forged_payload = base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()
    bad_sig = sig[:-2] + ("AA" if sig[-2:] != "AA" else "BB")
    for forged in (f"{header}.{forged_payload}.{sig}", f"{header}.{payload}.{bad_sig}", f"{header}.{payload}."):
        with pytest.raises(tokens.TokenError):
            tokens.verify_viewer_token(forged, "stream", CAM_B)


def test_stream_token_other_key_scope_and_user_jwt():
    foreign = jwt.encode({"aud": "camera-ai:stream", "sub": USER_A, "cam": CAM_A, "iat": 1, "exp": 9999999999,
                          "jti": "x"}, "x" * 40, algorithm="HS256")
    playback, _ = tokens.issue_viewer_token("playback", CAM_A, USER_A)
    for bad in (foreign, playback, hs256_token(USER_A), None, ""):
        with pytest.raises(tokens.TokenError):
            tokens.verify_viewer_token(bad, "stream", CAM_A)
    assert tokens.verify_viewer_token(playback, "playback", CAM_A).camera_id == CAM_A


def test_device_token_hashing():
    t = tokens.generate_device_token()
    assert len(t) >= 43 and t != tokens.generate_device_token()
    h = tokens.hash_device_token(t)
    assert len(h) == 64 and t not in h
    assert tokens.device_token_matches(t, h)
    assert tokens.device_token_matches(t, h.upper())
    assert not tokens.device_token_matches(t + "x", h)
    assert not tokens.device_token_matches(None, h)
    assert not tokens.device_token_matches(t, None)


# =============================================================== camera ownership

def test_camera_access_owner_admin_other():
    access = fake_access()
    assert access.authorize(AuthUser(USER_A), CAM_A) == CAM_A
    assert access.authorize(AuthUser(ADMIN), CAM_A) == CAM_A
    for user, cam, code in [
        (USER_B, CAM_A, 403),
        (USER_A, "cccccccc-cccc-4ccc-8ccc-cccccccccccc", 403),  # unknown camera looks like "not yours"
        (USER_A, "not-a-uuid", 400),
        (USER_A, "../" + CAM_A, 400),
    ]:
        with pytest.raises(HTTPException) as exc:
            access.authorize(AuthUser(user), cam)
        assert exc.value.status_code == code


def test_camera_access_cache():
    repo = FakeCameraRepo()
    access = CameraAccessService(repo, FakeRoleRepo(), ttl=30)
    for _ in range(3):
        access.authorize(AuthUser(USER_A), CAM_A)
    assert repo.owner_calls == 1
    uncached_repo = FakeCameraRepo()
    uncached = CameraAccessService(uncached_repo, FakeRoleRepo(), ttl=0)
    for _ in range(3):
        uncached.authorize(AuthUser(USER_A), CAM_A)
    assert uncached_repo.owner_calls == 3


def test_camera_access_db_down_is_503():
    class Broken(FakeCameraRepo):
        def get_owner_id(self, camera_id):
            raise RuntimeError("supabase down")

    access = CameraAccessService(Broken(), FakeRoleRepo())
    with pytest.raises(HTTPException) as exc:
        access.authorize(AuthUser(USER_A), CAM_A)
    assert exc.value.status_code == 503


# =============================================================== the real app

class FakeRecorder:
    def __init__(self, camera_id):
        self.camera_id = camera_id
        self.camera_info = None
        self.frames = []
        self.flags = {}

    def push_frame(self, frame):
        self.frames.append(frame)

    @property
    def hub(self):
        hub = FrameHub(self.camera_id)
        hub.close()  # no frames: /video_stream answers 200 with an empty body
        return hub

    def set_face_recognition(self, enabled):
        self.flags["face"] = enabled

    def set_person_detection(self, enabled):
        self.flags["person"] = enabled


class FakeCameraManager:
    def __init__(self):
        self.recorders = {}

    def get(self, camera_id):
        return self.recorders.get(camera_id)

    def get_or_create(self, camera_id):
        return self.recorders.setdefault(camera_id, FakeRecorder(camera_id))

    def connect(self, camera_id, session):
        return self.recorders.get(camera_id), None

    def disconnect(self, camera_id, session):
        return True

    def status(self, camera_id):
        return {"camera_id": camera_id, "state": "active" if camera_id in self.recorders else "offline"}

    def all_camera_ids(self):
        return list(self.recorders)

    def stop_all(self):
        pass


@pytest.fixture
def app_client():
    from app.main import app

    install_hs256_verifier()
    with TestClient(app) as client:
        app.state.camera_access = fake_access()
        app.state.camera_manager = FakeCameraManager()
        yield app, client


from app.main import app as _app  # noqa: E402

PUBLIC_PATHS = {"/healthz", "/readyz", "/openapi.json", "/docs", "/docs/oauth2-redirect", "/redoc", "/metrics", "/internal/mediamtx/auth"}
# /internal/mediamtx/auth authenticates its caller (hook secret / private network) and judges the
# credentials in its body instead of a user JWT: covered by tests/test_mediamtx_auth.py.
API_ROUTES = sorted(
    {(r.path, m) for r in _app.routes if isinstance(r, APIRoute) and r.path not in PUBLIC_PATHS for m in r.methods}
)


def _request_kwargs(path, method, *, as_user):
    """A request that would succeed for USER_A (owner of CAM_A); ``as_user`` picks the caller."""
    url = path.format(camera_id=CAM_A, day="2025-01-10", album_name="bob", name="193000_000_abcdef12.jpg")
    stream_token_a, _ = tokens.issue_viewer_token("stream", CAM_A, USER_A)
    headers = bearer(as_user) if as_user else {}
    kwargs = {"headers": headers}
    if path == "/video_stream":
        # No bearer here: the stream token *is* the auth. A non-owner only has tokens for other cameras.
        kwargs["headers"] = {}
        params = {"camera_id": CAM_A}
        if as_user:
            params["token"] = tokens.issue_viewer_token("stream", CAM_B, as_user)[0]
        kwargs["params"] = params
    elif path.endswith("/snapshot/{day}/{name}"):
        # Like /video_stream: the snapshot token (bound to one camera) is the auth, no bearer.
        kwargs["headers"] = {}
        if as_user:
            kwargs["params"] = {"token": tokens.issue_viewer_token("snapshot", CAM_B, as_user)[0]}
    elif path == "/play_video":
        kwargs["params"] = {"camera_id": CAM_A, "filename": "2025-01-10/record_101010.mp4"}
    elif path.endswith("/playback-url"):
        kwargs["params"] = {"start": "2026-01-01T00:00:00+00:00"}
    elif path == "/known_faces/upload":
        kwargs["data"] = {"camera_id": CAM_A, "album_name": "bob"}
        kwargs["files"] = [("files", ("a.jpg", b"\xff\xd8\xff", "image/jpeg"))]
    elif method == "POST":
        kwargs["json"] = {
            "camera_id": CAM_A, "day": "2025-01-10", "image_name": "a.jpg", "album_name": "bob",
            "enabled": True, "token": stream_token_a,
        }
    return url, kwargs


def test_route_inventory():
    paths = {p for p, _ in API_ROUTES}
    # If this fails, a route was added: make sure it is authenticated, then update the list.
    assert paths == {
        "/cameras/{camera_id}/stream-token", "/cameras/{camera_id}/playback-token",
        "/cameras/{camera_id}/device-token", "/video_stream", "/close_stream", "/video_days",
        "/video_day_detail", "/play_video", "/videos/delete", "/image_days", "/get_images/{camera_id}/{day}",
        "/images/delete", "/known_faces/albums", "/known_faces/images/{camera_id}/{album_name}",
        "/known_faces/upload", "/known_faces/delete", "/update_zone",
        "/cameras/{camera_id}/features/face-recognition", "/cameras/{camera_id}/features/person-detection",
        "/cameras/{camera_id}/status", "/notification-accounts/refresh",
        "/cameras/{camera_id}/recordings", "/cameras/{camera_id}/playback-url",
        "/events/search", "/cameras/{camera_id}/snapshot/{day}/{name}",
    }


@pytest.mark.parametrize("path,method", API_ROUTES)
def test_every_route_requires_auth(app_client, path, method):
    app, client = app_client
    url, kwargs = _request_kwargs(path, method, as_user=None)
    r = client.request(method, url, **kwargs)
    assert r.status_code == 401, r.text
    assert app.state.camera_manager.recorders == {}


# Routes that act on the caller's own data only (no camera): nothing to forbid beyond a valid JWT.
# /events/search answers only with the caller's own cameras (tests/test_ai_search.py covers the isolation).
USER_SCOPED_PATHS = {"/notification-accounts/refresh", "/events/search"}


@pytest.mark.parametrize("path,method", [r for r in API_ROUTES if r[0] not in USER_SCOPED_PATHS])
def test_every_route_forbids_non_owner(app_client, path, method):
    app, client = app_client
    url, kwargs = _request_kwargs(path, method, as_user=USER_B)
    r = client.request(method, url, **kwargs)
    assert r.status_code == 403, r.text
    assert app.state.camera_manager.recorders == {}


def test_bad_bearer_tokens_are_401(app_client):
    _, client = app_client
    url = f"/cameras/{CAM_A}/stream-token"
    for headers in (
        {"Authorization": "Bearer garbage"},
        {"Authorization": f"Basic {hs256_token(USER_A)}"},
        bearer(USER_A, exp=1),
        {"Authorization": "Bearer " + hs256_token(USER_A, secret="another-secret-another-secret-xx")},
    ):
        assert client.post(url, headers=headers).status_code == 401


def test_public_routes(app_client):
    _, client = app_client
    assert client.get("/healthz").json() == {"status": "ok"}
    assert client.get("/openapi.json").status_code == 200


def test_owner_stream_flow(app_client):
    app, client = app_client
    r = client.post(f"/cameras/{CAM_A}/stream-token", headers=bearer(USER_A))
    assert r.status_code == 200
    body = r.json()
    assert body["expires_in"] == 60 and body["stream_url"].startswith("/video_stream?")
    # No recorder (camera never connected): 404, and viewing does not create one
    assert client.get(body["stream_url"]).status_code == 404
    assert app.state.camera_manager.recorders == {}
    app.state.camera_manager.get_or_create(CAM_A)  # camera connected
    assert client.get(body["stream_url"]).status_code == 200
    # Camera B's viewer cannot reuse camera A's token
    assert client.get("/video_stream", params={"camera_id": CAM_B, "token": body["token"]}).status_code == 403
    assert client.get("/video_stream", params={"camera_id": CAM_A, "token": body["token"] + "x"}).status_code == 401
    # close: own token OK, garbage 400
    assert client.post("/close_stream", json={"token": body["token"]}, headers=bearer(USER_A)).status_code == 200
    assert client.post("/close_stream", json={"token": "x"}, headers=bearer(USER_A)).status_code == 400
    # admin can get a token for someone else's camera
    assert client.post(f"/cameras/{CAM_A}/stream-token", headers=bearer(ADMIN)).status_code == 200


def test_owner_playback_token(app_client):
    _, client = app_client
    tok = client.post(f"/cameras/{CAM_A}/playback-token", headers=bearer(USER_A)).json()["token"]
    params = {"camera_id": CAM_A, "filename": "2025-01-10/record_101010.mp4"}
    # Authorized, but the file does not exist → 404 (not 401/403)
    assert client.get("/play_video", params={**params, "token": tok}).status_code == 404
    assert client.get("/play_video", params=params, headers=bearer(USER_A)).status_code == 404
    assert client.get("/play_video", params={**params, "camera_id": CAM_B, "token": tok}).status_code == 403
    stream_tok = tokens.issue_viewer_token("stream", CAM_A, USER_A)[0]
    assert client.get("/play_video", params={**params, "token": stream_tok}).status_code == 401


def test_owner_feature_toggle(app_client):
    app, client = app_client
    url = f"/cameras/{CAM_A}/features/person-detection"
    # Offline camera: accepted, but no recorder is created (no model loading)
    r = client.post(url, json={"enabled": True}, headers=bearer(USER_A))
    assert r.status_code == 200 and r.json()["live"] is False
    assert app.state.camera_manager.recorders == {}
    # Running recorder: applied live
    app.state.camera_manager.get_or_create(CAM_A)
    r = client.post(url, json={"enabled": True}, headers=bearer(USER_A))
    assert r.json()["live"] is True
    assert app.state.camera_manager.recorders[CAM_A].flags == {"person": True}


# =============================================================== websocket + device token

def _ws_rejected(client, url, **kwargs):
    with pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect(url, **kwargs):
            pass
    return exc.value.code


@pytest.mark.parametrize("url,headers", [
    (f"/ws_camera/{CAM_A}", {}),
    (f"/ws_camera/{CAM_A}", {"Authorization": "Bearer wrong-token"}),
    (f"/ws_camera/{CAM_A}?token=wrong-token", {}),
    (f"/ws_camera/{CAM_B}", {"Authorization": f"Bearer {DEVICE_TOKEN_A}"}),  # token of another camera
    ("/ws_camera/cccccccc-cccc-4ccc-8ccc-cccccccccccc", {"Authorization": f"Bearer {DEVICE_TOKEN_A}"}),
    ("/ws_camera/not-a-uuid", {"Authorization": f"Bearer {DEVICE_TOKEN_A}"}),
])
def test_ws_rejected_before_accept(app_client, url, headers):
    app, client = app_client
    assert _ws_rejected(client, url, headers=headers) == 4401
    assert app.state.camera_manager.recorders == {}


@pytest.mark.parametrize("url,headers", [
    (f"/ws_camera/{CAM_A}", {"Authorization": f"Bearer {DEVICE_TOKEN_A}"}),
    (f"/ws_camera/{CAM_A}?token={DEVICE_TOKEN_A}", {}),
])
def test_ws_accepts_device_token(app_client, url, headers):
    app, client = app_client
    with client.websocket_connect(url, headers=headers) as ws:
        ws.send_text(json.dumps({"type": "hello", "camera_info": {"name": "cam"}}))
    assert app.state.camera_manager.recorders[CAM_A].camera_info == {"name": "cam"}


def test_device_token_rotation(app_client):
    app, client = app_client
    r = client.post(f"/cameras/{CAM_A}/device-token", headers=bearer(USER_A))
    assert r.status_code == 200
    new = r.json()["device_token"]
    assert new != DEVICE_TOKEN_A
    stored = app.state.camera_access.camera_repo.device_hashes[CAM_A]
    assert stored == tokens.hash_device_token(new)
    assert _ws_rejected(client, f"/ws_camera/{CAM_A}", headers={"Authorization": f"Bearer {DEVICE_TOKEN_A}"}) == 4401
    with client.websocket_connect(f"/ws_camera/{CAM_A}", headers={"Authorization": f"Bearer {new}"}):
        pass
