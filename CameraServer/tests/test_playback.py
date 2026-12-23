"""P2-5: recordings index + playback URLs in both pipeline modes (fake MediaMTX /list, real tokens)."""

from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit

import pytest
import requests
from fastapi.testclient import TestClient

from app.core import tokens
from app.core.config import Settings
from app.services import mediamtx_client as mc
from app.services.mediamtx_client import MediaMTXPlaybackClient, MediaMTXUnavailable, Span
from app.services.playback_service import PlaybackService, public_playback_base
from auth_helpers import ADMIN, CAM_A, CAM_B, USER_A, USER_B, bearer, fake_access, install_hs256_verifier

UTC = timezone.utc
T0 = datetime(2026, 12, 23, 8, 0, 0, tzinfo=UTC)


def iso(dt):
    return dt.isoformat().replace("+00:00", "Z")


def entry(start, seconds):
    return {"start": iso(start), "duration": seconds, "url": "http://x/get?ignored"}


class FakeResponse:
    def __init__(self, status=200, body=None):
        self.status_code = status
        self._body = body

    def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


class FakeHttp:
    """Stands in for ``requests``: records calls, answers /list from ``entries``."""

    def __init__(self, entries=None, status=200, error=None):
        self.entries, self.status, self.error = entries, status, error
        self.calls = []

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append({"url": url, "params": params, "headers": headers, "timeout": timeout})
        if self.error:
            raise self.error
        return FakeResponse(self.status, self.entries)


def media_settings(**kw):
    return Settings(supabase_url="http://localhost:54321", supabase_key="k", pipeline_mode="media_server", **kw)


def media_service(entries, **kw):
    http = FakeHttp(entries)
    client = MediaMTXPlaybackClient("http://mediamtx:9996", http=http)
    return PlaybackService(media_settings(**kw), client), http


# ===================================================================== /list normalisation

def test_parse_rfc3339_handles_go_nanoseconds_and_rejects_naive():
    assert mc.parse_rfc3339("2026-12-23T08:49:35.094605123Z") == datetime(2026, 12, 23, 8, 49, 35, 94605, tzinfo=UTC)
    assert mc.parse_rfc3339("2026-12-23T15:49:35+07:00") == datetime(2026, 12, 23, 8, 49, 35, tzinfo=UTC)
    assert mc.parse_rfc3339("2026-12-23T08:49:35") is None
    assert mc.parse_rfc3339("garbage") is None and mc.parse_rfc3339(None) is None


def test_spans_from_list_sorts_merges_and_skips_garbage():
    entries = [
        entry(T0 + timedelta(seconds=300), 60),                 # later, separate
        entry(T0, 60),
        entry(T0 + timedelta(seconds=61), 60),                  # 1 s gap: same recording
        {"start": "nope", "duration": 5}, {"start": iso(T0), "duration": 0}, {"start": iso(T0), "duration": "x"},
        "junk",
    ]
    spans = mc.spans_from_list(entries)
    assert spans == [Span(T0, T0 + timedelta(seconds=121)), Span(T0 + timedelta(seconds=300), T0 + timedelta(seconds=360))]
    assert mc.spans_from_list({"not": "a list"}) == []


def test_clip_spans():
    spans = [Span(T0, T0 + timedelta(seconds=100)), Span(T0 + timedelta(seconds=200), T0 + timedelta(seconds=300))]
    got = mc.clip_spans(spans, T0 + timedelta(seconds=50), T0 + timedelta(seconds=250))
    assert got == [Span(T0 + timedelta(seconds=50), T0 + timedelta(seconds=100)),
                   Span(T0 + timedelta(seconds=200), T0 + timedelta(seconds=250))]
    assert mc.clip_spans(spans, T0 + timedelta(seconds=100), T0 + timedelta(seconds=200)) == []


def test_client_list_sends_bearer_and_path_and_maps_errors():
    http = FakeHttp([entry(T0, 60)])
    spans = MediaMTXPlaybackClient("http://mediamtx:9996/", http=http).list_spans(CAM_A, "tok123")
    assert spans == [Span(T0, T0 + timedelta(seconds=60))]
    call = http.calls[0]
    assert call["url"] == "http://mediamtx:9996/list"
    assert call["params"] == {"path": f"cam/{CAM_A}"} and call["headers"] == {"Authorization": "Bearer tok123"}

    assert MediaMTXPlaybackClient("http://m", http=FakeHttp(status=404)).list_spans(CAM_A, "t") == []
    with pytest.raises(MediaMTXUnavailable):
        MediaMTXPlaybackClient("http://m", http=FakeHttp(status=403)).list_spans(CAM_A, "t")
    with pytest.raises(MediaMTXUnavailable):
        MediaMTXPlaybackClient("http://m", http=FakeHttp(error=requests.ConnectionError("boom"))).list_spans(CAM_A, "t")


# ===================================================================== media_server mode

def test_media_ranges_use_an_internal_playback_token_and_clip():
    seen = {}

    class Http(FakeHttp):
        def get(self, url, params=None, headers=None, timeout=None):
            seen["token"] = headers["Authorization"].removeprefix("Bearer ")
            return super().get(url, params, headers, timeout)

    http = Http([entry(T0, 600)])
    service = PlaybackService(media_settings(), MediaMTXPlaybackClient("http://m", http=http))
    spans = service.ranges(CAM_A, T0 + timedelta(seconds=100), T0 + timedelta(seconds=200))
    assert spans == [Span(T0 + timedelta(seconds=100), T0 + timedelta(seconds=200))]
    claims = tokens.verify_viewer_token(seen["token"], "playback", CAM_A)   # accepted by the auth hook's rules
    assert claims.camera_id == CAM_A
    with pytest.raises(tokens.WrongCameraError):
        tokens.verify_viewer_token(seen["token"], "playback", CAM_B)
    assert claims.expires_at - int(datetime.now(UTC).timestamp()) <= 31   # short-lived


def test_media_playback_url_is_bound_to_the_camera_and_expires():
    service, _ = media_service([entry(T0, 600)])
    plan = service.playback_url(CAM_A, USER_A, T0 + timedelta(seconds=90), 60, "http://host:9996")
    assert plan.mode == "media_server" and plan.offset_seconds == 0 and plan.duration_seconds == 60
    parts = urlsplit(plan.url)
    q = {k: v[0] for k, v in parse_qs(parts.query).items()}
    assert f"{parts.scheme}://{parts.netloc}{parts.path}" == "http://host:9996/get"
    assert q["path"] == f"cam/{CAM_A}" and q["format"] == "fmp4" and q["duration"] == "60.000"
    assert mc.parse_rfc3339(q["start"]) == T0 + timedelta(seconds=90)
    viewer = tokens.verify_viewer_token(q["token"], "playback", CAM_A)
    assert viewer.user_id == USER_A
    with pytest.raises(tokens.WrongCameraError):
        tokens.verify_viewer_token(q["token"], "playback", CAM_B)      # the hook would answer 403 for cam B
    with pytest.raises(tokens.TokenError):
        tokens.verify_viewer_token(q["token"], "stream", CAM_A)        # not usable as a stream token
    assert plan.expires_in == 900 and abs(viewer.expires_at - datetime.now(UTC).timestamp() - 900) < 5


def test_media_playback_url_clamps_to_recording_end_chunk_max_and_snaps_over_gaps():
    service, _ = media_service([entry(T0, 100), entry(T0 + timedelta(seconds=1000), 5000)], playback_chunk_max_seconds=600)
    # request longer than what is recorded in that stretch
    plan = service.playback_url(CAM_A, USER_A, T0 + timedelta(seconds=70), 500, "http://h:9996")
    assert plan.duration_seconds == 30
    # inside the gap: served from the start of the next recording, capped by the chunk size
    plan = service.playback_url(CAM_A, USER_A, T0 + timedelta(seconds=500), None, "http://h:9996")
    assert plan.start == T0 + timedelta(seconds=1000) and plan.duration_seconds == 600
    # past everything
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as exc:
        service.playback_url(CAM_A, USER_A, T0 + timedelta(days=1), 10, "http://h:9996")
    assert exc.value.status_code == 404


def test_public_base_url_rules():
    s = media_settings(mediamtx_playback_url="http://mediamtx:9996")
    assert public_playback_base(s, "https", "cams.example.com") == "https://cams.example.com:9996"
    assert public_playback_base(s, "http", "::1") == "http://[::1]:9996"
    s = media_settings(mediamtx_playback_public_url="https://play.example.com/mtx/")
    assert public_playback_base(s, "http", "ignored") == "https://play.example.com/mtx"


# ===================================================================== legacy_ws mode

def write_meta(root, cam, day, entries):
    import json
    folder = root / cam / day
    folder.mkdir(parents=True, exist_ok=True)
    for e in entries:
        (folder / e["file"]).write_bytes(b"x")
    (folder / "meta.json").write_text(json.dumps(entries), encoding="utf-8")


def legacy_entry(file, start, seconds):
    end = start + timedelta(seconds=seconds)
    return {"file": file, "started_at": start.isoformat(), "ended_at": end.isoformat(), "duration_ms": int(seconds * 1000)}


@pytest.fixture
def legacy_service(tmp_path):
    day = T0.astimezone().strftime("%Y-%m-%d")
    write_meta(tmp_path, CAM_A, day, [
        legacy_entry("record_000000.mp4", T0, 60),
        legacy_entry("record_000100.mp4", T0 + timedelta(seconds=60), 60),     # contiguous
        legacy_entry("record_000500.mp4", T0 + timedelta(seconds=500), 60),    # after a gap
    ])
    settings = Settings(supabase_url="http://localhost:54321", supabase_key="k", pipeline_mode="legacy_ws",
                        recordings_path=tmp_path)
    return PlaybackService(settings), day


def test_legacy_ranges_merge_contiguous_segments(legacy_service):
    service, _ = legacy_service
    assert service.mode == "legacy_ws"
    assert service.ranges(CAM_A, T0 - timedelta(hours=1), T0 + timedelta(hours=1)) == [
        Span(T0, T0 + timedelta(seconds=120)), Span(T0 + timedelta(seconds=500), T0 + timedelta(seconds=560))]
    assert service.ranges(CAM_B) == []


def test_legacy_playback_url_points_at_the_segment_with_an_offset(legacy_service):
    service, day = legacy_service
    plan = service.playback_url(CAM_A, USER_A, T0 + timedelta(seconds=75), 600, "ignored")
    assert plan.mode == "legacy_ws"
    parts = urlsplit(plan.url)
    q = {k: v[0] for k, v in parse_qs(parts.query).items()}
    assert parts.path == "/play_video" and q["camera_id"] == CAM_A and q["filename"] == f"{day}/record_000100.mp4"
    assert plan.offset_seconds == 15 and plan.duration_seconds == 45 and plan.start == T0 + timedelta(seconds=75)
    assert tokens.verify_viewer_token(q["token"], "playback", CAM_A).user_id == USER_A
    # in a gap -> next segment from its start
    plan = service.playback_url(CAM_A, USER_A, T0 + timedelta(seconds=300), None, "ignored")
    assert plan.offset_seconds == 0 and plan.start == T0 + timedelta(seconds=500) and plan.duration_seconds == 60


# ===================================================================== HTTP layer

@pytest.fixture
def api(legacy_service, monkeypatch):
    from app.api import video_routes
    from app.main import app

    service, _ = legacy_service
    monkeypatch.setattr(video_routes, "RECORDINGS_PATH", str(service.settings.recordings_path))
    install_hs256_verifier()
    with TestClient(app) as client:
        app.state.camera_access = fake_access()
        app.state.playback_service = service
        yield client, app


def test_recordings_endpoint_owner_only_and_validation(api):
    client, _ = api
    url = f"/cameras/{CAM_A}/recordings"
    params = {"from": (T0 - timedelta(hours=1)).isoformat(), "to": (T0 + timedelta(hours=1)).isoformat()}
    assert client.get(url, params=params).status_code == 401
    assert client.get(url, params=params, headers=bearer(USER_B)).status_code == 403
    r = client.get(url, params=params, headers=bearer(USER_A))
    assert r.status_code == 200
    body = r.json()
    assert body["mode"] == "legacy_ws" and body["camera_id"] == CAM_A
    assert [(x["start"], x["duration_seconds"]) for x in body["ranges"]] == [
        (iso(T0).replace("Z", ".000000Z"), 120.0), (iso(T0 + timedelta(seconds=500)).replace("Z", ".000000Z"), 60.0)]
    assert client.get(url, headers=bearer(ADMIN)).status_code == 200            # admin may see every camera
    assert client.get(url, params={"from": "2026-12-23T00:00:00"}, headers=bearer(USER_A)).status_code == 400   # naive
    assert client.get(url, params={**params, "to": params["from"]}, headers=bearer(USER_A)).status_code == 400
    assert client.get(url, params={"from": "yesterday"}, headers=bearer(USER_A)).status_code == 422


def test_playback_url_endpoint_owner_only(api):
    client, _ = api
    url = f"/cameras/{CAM_A}/playback-url"
    params = {"start": (T0 + timedelta(seconds=10)).isoformat()}
    assert client.get(url, params=params).status_code == 401
    assert client.get(url, params=params, headers=bearer(USER_B)).status_code == 403
    assert client.get(url, headers=bearer(USER_A)).status_code == 422             # start is required
    r = client.get(url, params=params, headers=bearer(USER_A))
    assert r.status_code == 200 and r.json()["mode"] == "legacy_ws" and r.json()["offset_seconds"] == 10
    assert r.json()["url"].startswith("/play_video?")
    r = client.get(url, params={"start": (T0 + timedelta(days=3)).isoformat()}, headers=bearer(USER_A))
    assert r.status_code == 404
    # the URL it returned really plays: /play_video accepts the embedded token
    played = client.get(client.get(url, params=params, headers=bearer(USER_A)).json()["url"])
    assert played.status_code == 200


def test_media_mode_endpoint_reports_unavailable_playback_server_as_502():
    from app.main import app

    service = PlaybackService(media_settings(), MediaMTXPlaybackClient("http://m", http=FakeHttp(error=requests.Timeout())))
    install_hs256_verifier()
    with TestClient(app) as client:
        app.state.camera_access = fake_access()
        app.state.playback_service = service
        r = client.get(f"/cameras/{CAM_A}/recordings", headers=bearer(USER_A))
        assert r.status_code == 502
        assert client.get(f"/cameras/{CAM_A}/playback-url", params={"start": iso(T0)}, headers=bearer(USER_A)).status_code == 502
