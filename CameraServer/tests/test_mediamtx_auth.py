"""P2-1: MediaMTX auth hook — allow/deny decision table and the HTTP route."""

import base64
import logging

import pytest
from fastapi.testclient import TestClient

from app.core import tokens
from app.core.auth import AuthUnavailable
from app.core.config import Settings
from app.services.mediamtx_auth import HookRequest, MediaMTXAuthorizer, camera_id_from_path
from auth_helpers import CAM_A, CAM_B, DEVICE_TOKEN_A, USER_A, fake_access

INTERNAL_USER = "internal"
INTERNAL_PASSWORD = "internal-password-0123456789"
PATH_A = f"cam/{CAM_A}"
PATH_B = f"cam/{CAM_B}"


def authorizer(access=None, *, internal_password=INTERNAL_PASSWORD, metrics_anonymous=True):
    return MediaMTXAuthorizer(access or fake_access(), internal_user=INTERNAL_USER,
                              internal_password=internal_password, metrics_anonymous=metrics_anonymous)


def stream_token(camera_id=CAM_A, ttl=None):
    return tokens.issue_viewer_token("stream", camera_id, USER_A, ttl=ttl)[0]


def playback_token(camera_id=CAM_A, ttl=None):
    return tokens.issue_viewer_token("playback", camera_id, USER_A, ttl=ttl)[0]


def expired(scope):
    # ttl=-60: exp is in the past (beyond PyJWT's default zero leeway).
    return tokens.issue_viewer_token(scope, CAM_A, USER_A, ttl=-60)[0]


# (action, path, user, password, token) -> expected status
CASES = [
    # ---- publish: device token ----
    ("publish", PATH_A, "camera", DEVICE_TOKEN_A, "", 200),
    ("publish", PATH_A, "", "", DEVICE_TOKEN_A, 200),              # WHIP: Authorization: Bearer
    ("publish", PATH_A, "", "", "", 401),                          # RTSP first try: challenge
    ("publish", PATH_A, "camera", "wrong-token", "", 401),
    ("publish", PATH_B, "camera", DEVICE_TOKEN_A, "", 401),        # CAM_B has no device token
    ("publish", PATH_A, "viewer", "@stream", "", 401),             # a viewer token cannot publish
    ("publish", PATH_A, INTERNAL_USER, INTERNAL_PASSWORD, "", 403),  # internal credential never publishes
    ("publish", "cam/not-a-uuid", "camera", DEVICE_TOKEN_A, "", 403),
    ("publish", "other/path", "camera", DEVICE_TOKEN_A, "", 403),
    # ---- read: stream token bound to the camera ----
    ("read", PATH_A, "viewer", "@stream", "", 200),
    ("read", PATH_A, "", "", "@stream", 200),                      # WHEP / HLS bearer
    ("read", PATH_A, "", "", "", 401),
    ("read", PATH_A, "viewer", "garbage", "", 401),
    ("read", PATH_A, "viewer", "@stream_expired", "", 401),
    ("read", PATH_A, "viewer", "@stream_cam_b", "", 403),          # issued for another camera
    ("read", PATH_A, "viewer", "@playback", "", 401),              # wrong scope
    ("read", PATH_A, "camera", DEVICE_TOKEN_A, "", 401),           # device token cannot read
    ("read", PATH_A, INTERNAL_USER, INTERNAL_PASSWORD, "", 200),   # AI worker (P2-2)
    ("read", PATH_A, INTERNAL_USER, "wrong", "", 401),
    ("read", PATH_A, "someone", INTERNAL_PASSWORD, "", 401),       # right password, wrong user
    ("read", "", INTERNAL_USER, INTERNAL_PASSWORD, "", 403),       # not a camera path
    # ---- playback: playback token ----
    ("playback", PATH_A, "", "", "@playback", 200),
    ("playback", PATH_A, "viewer", "@playback", "", 200),
    ("playback", PATH_A, "", "", "", 401),
    ("playback", PATH_A, "", "", "@playback_expired", 401),
    ("playback", PATH_A, "", "", "@playback_cam_b", 403),
    ("playback", PATH_A, "", "", "@stream", 401),                  # wrong scope
    ("playback", PATH_A, INTERNAL_USER, INTERNAL_PASSWORD, "", 200),  # API playback proxy (P2-5)
    # ---- api / metrics / others ----
    ("api", "", INTERNAL_USER, INTERNAL_PASSWORD, "", 200),
    ("api", "", "", "", "", 401),
    ("api", "", "viewer", "@stream", "", 403),
    ("metrics", "", "", "", "", 200),                              # MEDIAMTX_METRICS_ANONYMOUS default
    ("pprof", "", INTERNAL_USER, INTERNAL_PASSWORD, "", 403),
    ("ui", "", INTERNAL_USER, INTERNAL_PASSWORD, "", 403),
    ("bogus", PATH_A, "camera", DEVICE_TOKEN_A, "", 403),
    ("", PATH_A, "camera", DEVICE_TOKEN_A, "", 403),
]


def _materialize(value):
    return {
        "@stream": lambda: stream_token(),
        "@stream_cam_b": lambda: stream_token(CAM_B),
        "@stream_expired": lambda: expired("stream"),
        "@playback": lambda: playback_token(),
        "@playback_cam_b": lambda: playback_token(CAM_B),
        "@playback_expired": lambda: expired("playback"),
    }.get(value, lambda: value)()


@pytest.mark.parametrize("action,path,user,password,token,expected", CASES)
def test_decision_table(action, path, user, password, token, expected):
    req = HookRequest(action=action, path=path, user=user, password=_materialize(password),
                      token=_materialize(token), protocol="rtsp")
    decision = authorizer().decide(req)
    assert decision.status == expected, decision.reason
    assert decision.allowed == (expected == 200)


def test_camera_path_parsing():
    assert camera_id_from_path(PATH_A) == CAM_A
    assert camera_id_from_path(f"cam/{CAM_A.upper()}") == CAM_A
    for bad in ("", "cam/", f"cam/{CAM_A}/x", f"x/cam/{CAM_A}", f"cam//{CAM_A}", "cam/../etc"):
        assert camera_id_from_path(bad) is None


def test_internal_credential_disabled_without_password():
    a = authorizer(internal_password=None)
    assert a.decide(HookRequest(action="read", path=PATH_A, user=INTERNAL_USER, password="")).status == 401
    assert a.decide(HookRequest(action="api", user=INTERNAL_USER, password="x")).status == 403


def test_metrics_needs_internal_when_not_anonymous():
    a = authorizer(metrics_anonymous=False)
    assert a.decide(HookRequest(action="metrics")).status == 401
    assert a.decide(HookRequest(action="metrics", user="x", password="y")).status == 403
    assert a.decide(HookRequest(action="metrics", user=INTERNAL_USER, password=INTERNAL_PASSWORD)).status == 200


def test_device_lookup_unavailable_is_503():
    class DownAccess:
        def verify_device_token(self, camera_id, token):
            raise AuthUnavailable("db down")

    d = authorizer(DownAccess()).decide(HookRequest(action="publish", path=PATH_A, password=DEVICE_TOKEN_A))
    assert d.status == 503 and not d.allowed


def test_device_token_checked_every_time():
    access = fake_access()
    a = authorizer(access)
    assert a.decide(HookRequest(action="publish", path=PATH_A, password=DEVICE_TOKEN_A)).allowed
    access.camera_repo.device_hashes[CAM_A] = "0" * 64  # rotated
    assert not a.decide(HookRequest(action="publish", path=PATH_A, password=DEVICE_TOKEN_A)).allowed


# ---------------------------------------------------------------------------
# Route
# ---------------------------------------------------------------------------

@pytest.fixture
def hook_client(monkeypatch):
    from app.api import mediamtx_routes
    from app.main import app

    monkeypatch.setattr(mediamtx_routes.settings, "mediamtx_hook_secret", None)
    with TestClient(app) as client:
        app.state.camera_access = fake_access()
        app.state.mediamtx_authorizer = authorizer(app.state.camera_access)
        yield client, monkeypatch, mediamtx_routes
    app.state.mediamtx_authorizer = None


def _basic(user, password):
    return {"Authorization": "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()}


def test_route_allows_and_denies(hook_client):
    client, _, _ = hook_client
    body = {"action": "publish", "path": PATH_A, "user": "camera", "password": DEVICE_TOKEN_A,
            "token": None, "ip": "172.18.0.5", "protocol": "rtsp", "id": "x", "query": ""}
    assert client.post("/internal/mediamtx/auth", json=body).status_code == 200
    assert client.post("/internal/mediamtx/auth", json={**body, "password": "nope"}).status_code == 401
    assert client.post("/internal/mediamtx/auth", json={**body, "password": ""}).status_code == 401
    r = client.post("/internal/mediamtx/auth", json={**body, "action": "read", "password": stream_token(CAM_B)})
    assert r.status_code == 403
    assert client.post("/internal/mediamtx/auth", content=b"not json",
                       headers={"Content-Type": "application/json"}).status_code == 400
    assert client.post("/internal/mediamtx/auth", json=["list"]).status_code == 400


def test_route_requires_hook_secret_when_set(hook_client):
    client, monkeypatch, routes = hook_client
    monkeypatch.setattr(routes.settings, "mediamtx_hook_secret", "hook-secret-xyz")
    body = {"action": "publish", "path": PATH_A, "user": "camera", "password": DEVICE_TOKEN_A}
    assert client.post("/internal/mediamtx/auth", json=body).status_code == 403
    assert client.post("/internal/mediamtx/auth", json=body, headers=_basic("mediamtx", "wrong")).status_code == 403
    assert client.post("/internal/mediamtx/auth", json=body, headers={"Authorization": "Basic %%%"}).status_code == 403
    assert client.post("/internal/mediamtx/auth", json=body,
                       headers=_basic("mediamtx", "hook-secret-xyz")).status_code == 200


def test_route_without_secret_only_private_callers(hook_client):
    _, _, routes = hook_client

    class Req:
        def __init__(self, host):
            self.client = type("C", (), {"host": host})() if host else None
            self.headers = {}

    for host, ok in [("127.0.0.1", True), ("172.18.0.3", True), ("192.168.1.20", True), ("::1", True),
                     ("8.8.8.8", False), ("2001:4860::1", False), (None, False), ("not-an-ip", False)]:
        assert routes.caller_allowed(Req(host)) is ok, host


def test_route_never_logs_credentials(hook_client, caplog):
    client, _, _ = hook_client
    secret_stream = stream_token(CAM_B)
    caplog.set_level(logging.DEBUG)
    for body in (
        {"action": "publish", "path": PATH_A, "password": DEVICE_TOKEN_A},
        {"action": "publish", "path": PATH_A, "password": "wrong-device-token-zzz"},
        {"action": "read", "path": PATH_A, "token": secret_stream},
        {"action": "read", "path": PATH_A, "user": INTERNAL_USER, "password": INTERNAL_PASSWORD},
    ):
        client.post("/internal/mediamtx/auth", json=body)
    text = caplog.text
    for secret in (DEVICE_TOKEN_A, "wrong-device-token-zzz", secret_stream, INTERNAL_PASSWORD):
        assert secret not in text


# ---------------------------------------------------------------------------
# pipeline_mode
# ---------------------------------------------------------------------------

def _settings(monkeypatch, **env):
    for k in ("PIPELINE_MODE", "RECORDING_ENABLED", "MEDIAMTX_HOOK_SECRET", "MEDIAMTX_INTERNAL_PASSWORD"):
        monkeypatch.delenv(k, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    return Settings(_env_file=None)


def test_pipeline_mode_switches_api_recording(monkeypatch):
    s = _settings(monkeypatch)
    assert s.pipeline_mode == "legacy_ws" and s.api_recording_enabled
    assert not _settings(monkeypatch, PIPELINE_MODE="media_server").api_recording_enabled
    assert not _settings(monkeypatch, RECORDING_ENABLED="false").api_recording_enabled
    assert _settings(monkeypatch, MEDIAMTX_HOOK_SECRET="  ").mediamtx_hook_secret is None
    assert _settings(monkeypatch, MEDIAMTX_INTERNAL_PASSWORD="").mediamtx_internal_password is None
    with pytest.raises(ValueError):
        _settings(monkeypatch, PIPELINE_MODE="rtsp")


# ---- P2-5: <video src="…/get?…&token="> cannot send a header: the token rides in the query ----

def _q(token):
    from urllib.parse import urlencode
    return urlencode({"path": PATH_A, "start": "2026-12-23T08:00:00Z", "duration": "60", "token": token})


def test_query_token_is_accepted_for_playback_and_read():
    az = authorizer()
    ok = az.decide(HookRequest(action="playback", path=PATH_A, query=_q(playback_token())))
    assert ok.status == 200 and ok.identity == "viewer"
    assert az.decide(HookRequest(action="read", path=PATH_A, protocol="rtsp", query=f"token={stream_token()}")).status == 200


@pytest.mark.parametrize("token,expected", [
    ("", 401), ("garbage", 401), ("@expired", 401), ("@cam_b", 403), ("@stream_scope", 401),
])
def test_query_token_is_checked_like_a_header_token(token, expected):
    value = {"@expired": lambda: expired("playback"), "@cam_b": lambda: playback_token(CAM_B),
             "@stream_scope": lambda: stream_token()}.get(token, lambda: token)()
    assert authorizer().decide(HookRequest(action="playback", path=PATH_A, query=_q(value))).status == expected


def test_query_token_never_publishes():
    # a device token in a URL would end up in access logs: publish only takes password / Bearer
    req = HookRequest(action="publish", path=PATH_A, query=f"token={DEVICE_TOKEN_A}")
    assert authorizer().decide(req).status == 401
