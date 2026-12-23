"""P2-4: overlay websocket relay (auth, latest-only, Redis down, disconnect), media_server camera status
from MediaMTX (BUG-22) and the live sources returned with a stream token."""

import asyncio
import json
import time

import fakeredis
import pytest
import redis
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.core.config import settings
from app.core.tokens import issue_viewer_token
from app.messaging.schemas import detections_stream
from app.services.detections_relay import DetectionsRelay
from app.services.media_status import MediaServerStatus
from auth_helpers import CAM_A, CAM_B, USER_A, bearer, fake_access, install_hs256_verifier


def _entry(seq: int, ts: float | None = None, tracks=None) -> dict:
    return {
        "v": "1", "ts": f"{(ts if ts is not None else time.time()):.3f}", "w": "640", "h": "360",
        "seq": str(seq), "detect": "1", "fps": "9.5",
        "tracks": json.dumps(tracks if tracks is not None else [
            {"id": 1, "bbox_norm": [0.1, 0.2, 0.3, 0.9], "score": 0.9, "label": "person",
             "identity": None, "identity_score": 0.0, "zones": []}]),
    }


class FakeWebSocket:
    """Enough of Starlette's WebSocket for DetectionsRelay.serve."""

    def __init__(self, send_delay: float = 0.0):
        self.sent: list[dict] = []
        self.send_delay = send_delay
        self.incoming: asyncio.Queue = asyncio.Queue()

    async def send_text(self, text: str) -> None:
        if self.send_delay:
            await asyncio.sleep(self.send_delay)
        self.sent.append(json.loads(text))

    async def receive(self) -> dict:
        return await self.incoming.get()

    def disconnect(self) -> None:
        self.incoming.put_nowait({"type": "websocket.disconnect", "code": 1000})

    def of_type(self, kind: str) -> list[dict]:
        return [m for m in self.sent if m["type"] == kind]


async def _wait_for(pred, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        await asyncio.sleep(0.01)
    return False


# ============================================================================== relay (unit)

def test_relay_sends_hello_newest_then_follows():
    async def main():
        server = fakeredis.FakeServer()
        r = fakeredis.aioredis.FakeRedis(server=server)
        await r.xadd(detections_stream(CAM_A), _entry(1))
        await r.xadd(detections_stream(CAM_A), _entry(2))
        relay = DetectionsRelay(r, block_ms=200)
        ws = FakeWebSocket()
        task = asyncio.create_task(relay.serve(ws, CAM_A))
        assert await _wait_for(lambda: len(ws.of_type("detections")) >= 1)
        await r.xadd(detections_stream(CAM_A), _entry(3))
        assert await _wait_for(lambda: len(ws.of_type("detections")) >= 2)
        ws.disconnect()
        await asyncio.wait_for(task, 2)
        return ws

    ws = asyncio.run(main())
    assert ws.sent[0]["type"] == "hello" and ws.sent[0]["overlay"] is True
    seqs = [m["seq"] for m in ws.of_type("detections")]
    assert seqs == [2, 3]   # starts at the newest entry, never replays older ones
    d = ws.of_type("detections")[-1]
    assert d["w"] == 640 and d["tracks"][0]["bbox_norm"] == [0.1, 0.2, 0.3, 0.9]
    assert isinstance(d["age_ms"], int) and d["id"]


def test_relay_is_latest_only_for_a_slow_viewer():
    async def main():
        server = fakeredis.FakeServer()
        r = fakeredis.aioredis.FakeRedis(server=server)
        relay = DetectionsRelay(r, block_ms=200)
        ws = FakeWebSocket(send_delay=0.15)   # slow viewer: ~6 messages/s
        task = asyncio.create_task(relay.serve(ws, CAM_A))
        await asyncio.sleep(0.2)
        for seq in range(1, 41):               # 40 entries in ~0.4 s
            await r.xadd(detections_stream(CAM_A), _entry(seq))
            await asyncio.sleep(0.01)
        assert await _wait_for(lambda: any(m["seq"] == 40 for m in ws.of_type("detections")), 3)
        await asyncio.sleep(0.3)
        ws.disconnect()
        await asyncio.wait_for(task, 2)
        return ws

    ws = asyncio.run(main())
    seqs = [m["seq"] for m in ws.of_type("detections")]
    assert seqs[-1] == 40
    assert len(seqs) < 15, seqs             # skipped instead of queueing 40
    assert seqs == sorted(seqs)              # never goes back in time


def test_relay_jumps_to_newest_when_far_behind():
    async def main():
        server = fakeredis.FakeServer()
        r = fakeredis.aioredis.FakeRedis(server=server)
        await r.xadd(detections_stream(CAM_A), _entry(0))
        relay = DetectionsRelay(r, block_ms=200, read_count=5)
        ws = FakeWebSocket()
        task = asyncio.create_task(relay.serve(ws, CAM_A))
        assert await _wait_for(lambda: len(ws.of_type("detections")) == 1)
        pipe = r.pipeline()
        for seq in range(1, 21):
            pipe.xadd(detections_stream(CAM_A), _entry(seq))
        await pipe.execute()
        assert await _wait_for(lambda: any(m["seq"] == 20 for m in ws.of_type("detections")))
        ws.disconnect()
        await asyncio.wait_for(task, 2)
        return ws

    seqs = [m["seq"] for m in asyncio.run(main()).of_type("detections")]
    assert seqs == [0, 20]


def test_relay_pings_when_no_detections():
    async def main():
        r = fakeredis.aioredis.FakeRedis(server=fakeredis.FakeServer())
        relay = DetectionsRelay(r, block_ms=100)
        ws = FakeWebSocket()
        task = asyncio.create_task(relay.serve(ws, CAM_A))
        assert await _wait_for(lambda: len(ws.of_type("ping")) >= 2)
        ws.disconnect()
        await asyncio.wait_for(task, 2)
        return ws

    ws = asyncio.run(main())
    assert not ws.of_type("detections")


class FlakyRedis:
    """Async Redis stand-in: fails while ``down`` is True, then delegates to fakeredis."""

    def __init__(self, real):
        self.real = real
        self.down = True
        self.calls = 0

    async def xrevrange(self, *a, **kw):
        self.calls += 1
        if self.down:
            raise redis.ConnectionError("down")
        return await self.real.xrevrange(*a, **kw)

    async def xread(self, *a, **kw):
        self.calls += 1
        if self.down:
            raise redis.ConnectionError("down")
        return await self.real.xread(*a, **kw)


def test_relay_survives_redis_outage_and_recovers():
    async def main():
        real = fakeredis.aioredis.FakeRedis(server=fakeredis.FakeServer())
        flaky = FlakyRedis(real)
        relay = DetectionsRelay(flaky, block_ms=100, backoff_initial=0.02, backoff_max=0.05)
        ws = FakeWebSocket()
        task = asyncio.create_task(relay.serve(ws, CAM_A))
        assert await _wait_for(lambda: any(m == {"type": "status", "redis": False} for m in ws.sent))
        assert await _wait_for(lambda: flaky.calls >= 3)   # keeps retrying, connection stays open
        assert not task.done()
        flaky.down = False
        assert await _wait_for(lambda: any(m == {"type": "status", "redis": True} for m in ws.sent))
        await real.xadd(detections_stream(CAM_A), _entry(7))
        assert await _wait_for(lambda: len(ws.of_type("detections")) == 1)
        ws.disconnect()
        await asyncio.wait_for(task, 2)
        return ws

    ws = asyncio.run(main())
    assert ws.of_type("detections")[0]["seq"] == 7


def test_relay_stops_on_disconnect_while_blocked():
    from app.core.metrics import DETECTIONS_WS_CLIENTS

    async def main():
        r = fakeredis.aioredis.FakeRedis(server=fakeredis.FakeServer())
        relay = DetectionsRelay(r, block_ms=10_000)   # would block 10 s
        ws = FakeWebSocket()
        task = asyncio.create_task(relay.serve(ws, CAM_B))
        await asyncio.sleep(0.2)
        assert DETECTIONS_WS_CLIENTS.labels(CAM_B)._value.get() == 1
        t0 = time.monotonic()
        ws.disconnect()
        await asyncio.wait_for(task, 2)
        return time.monotonic() - t0

    assert asyncio.run(main()) < 1.0
    assert DETECTIONS_WS_CLIENTS.labels(CAM_B)._value.get() == 0


# ============================================================================== websocket route

@pytest.fixture
def app_client():
    from app.main import app

    install_hs256_verifier()
    with TestClient(app) as client:
        app.state.camera_access = fake_access()
        yield app, client


def test_ws_detections_rejects_bad_tokens(app_client):
    app, client = app_client
    other_camera, _ = issue_viewer_token("stream", CAM_B, USER_A)
    playback, _ = issue_viewer_token("playback", CAM_A, USER_A)
    expired, _ = issue_viewer_token("stream", CAM_A, USER_A, ttl=-10)
    for url in (f"/ws/detections/{CAM_A}", f"/ws/detections/{CAM_A}?token=garbage",
                f"/ws/detections/{CAM_A}?token={other_camera}", f"/ws/detections/{CAM_A}?token={playback}",
                f"/ws/detections/{CAM_A}?token={expired}"):
        with pytest.raises(WebSocketDisconnect) as exc:
            with client.websocket_connect(url) as ws:
                ws.receive_text()
        assert exc.value.code == 4401, url


def test_ws_detections_without_redis_says_overlay_off(app_client):
    app, client = app_client
    app.state.detections_relay = None
    token, _ = issue_viewer_token("stream", CAM_A, USER_A)
    with client.websocket_connect(f"/ws/detections/{CAM_A}?token={token}") as ws:
        hello = json.loads(ws.receive_text())
    assert hello == {"type": "hello", "camera_id": CAM_A, "v": 1, "overlay": False}


def test_ws_detections_relays_from_redis(app_client):
    app, client = app_client
    server = fakeredis.FakeServer()
    fakeredis.FakeRedis(server=server).xadd(detections_stream(CAM_A), _entry(5))
    app.state.detections_relay = DetectionsRelay(fakeredis.aioredis.FakeRedis(server=server), block_ms=200)
    token, _ = issue_viewer_token("stream", CAM_A, USER_A)
    try:
        with client.websocket_connect(f"/ws/detections/{CAM_A}?token={token}") as ws:
            assert json.loads(ws.receive_text())["type"] == "hello"
            msg = json.loads(ws.receive_text())
    finally:
        app.state.detections_relay = None
    assert msg["type"] == "detections" and msg["seq"] == 5 and msg["tracks"][0]["label"] == "person"


# ============================================================================== stream-token live sources

def test_stream_token_live_sources_legacy(app_client):
    app, client = app_client
    body = client.post(f"/cameras/{CAM_A}/stream-token", headers=bearer(USER_A)).json()
    assert body["pipeline_mode"] == "legacy_ws"
    assert body["live"]["mjpeg_url"].startswith("/video_stream?")
    assert body["live"]["whep_url"] is None and body["live"]["detections_ws"] is None


def test_stream_token_live_sources_media_server(app_client, monkeypatch):
    app, client = app_client
    monkeypatch.setattr(settings, "pipeline_mode", "media_server")
    monkeypatch.setattr(settings, "redis_url", "redis://redis:6379/0")
    body = client.post(f"/cameras/{CAM_A}/stream-token", headers=bearer(USER_A)).json()
    live = body["live"]
    assert live["whep_url"] == f"http://testserver:8889/cam/{CAM_A}/whep"
    assert live["hls_url"] == f"http://testserver:8888/cam/{CAM_A}/index.m3u8"
    assert live["mjpeg_url"] is None
    assert live["detections_ws"].startswith(f"/ws/detections/{CAM_A}?token=")
    monkeypatch.setattr(settings, "mediamtx_webrtc_public_url", "https://cams.example.test/webrtc/")
    live = client.post(f"/cameras/{CAM_A}/stream-token", headers=bearer(USER_A)).json()["live"]
    assert live["whep_url"] == f"https://cams.example.test/webrtc/cam/{CAM_A}/whep"


def test_mjpeg_refused_in_media_server_mode(app_client, monkeypatch):
    app, client = app_client
    monkeypatch.setattr(settings, "pipeline_mode", "media_server")
    token, _ = issue_viewer_token("stream", CAM_A, USER_A)
    r = client.get(f"/video_stream?camera_id={CAM_A}&token={token}")
    assert r.status_code == 409


# ============================================================================== media_server status (BUG-22)

class FakeMediaMTX:
    def __init__(self):
        self.items = []
        self.fail = False

    def list_paths(self):
        if self.fail:
            raise ConnectionError("mediamtx down")
        return self.items


def _path(camera_id, ready=True, received=0, readers=()):
    return {"name": f"cam/{camera_id}", "ready": ready, "source": {"type": "rtspSession", "id": "x"},
            "bytesReceived": received, "readers": [{"type": t, "id": str(i)} for i, t in enumerate(readers)]}


def test_media_status_online_and_is_online_sync():
    mtx, writes, clock = FakeMediaMTX(), [], [100.0]
    st = MediaServerStatus(mtx, online_writer=lambda c, o: writes.append((c, o)), clock=lambda: clock[0])
    assert st.status(CAM_A)["state"] == "offline"
    mtx.items = [_path(CAM_A, received=1000, readers=("rtspSession", "webRTCSession", "webRTCSession")),
                 {"name": "not-a-camera", "ready": True}]
    st.poll_once()
    s = st.status(CAM_A)
    assert s["state"] == "active" and s["online"] and s["connected"] and s["source"] == "mediamtx"
    assert s["viewers"] == 2 and s["readers"] == 3 and s["ai"] is None
    assert writes == [(CAM_A, True)]
    clock[0] += 2.0
    mtx.items = [_path(CAM_A, received=101000)]
    st.poll_once()
    assert st.status(CAM_A)["bitrate_kbps"] == 400.0   # 100 kB in 2 s
    assert writes == [(CAM_A, True)]                    # written on change only
    mtx.items = [_path(CAM_A, ready=False)]
    st.poll_once()
    assert st.status(CAM_A)["state"] == "idle" and writes[-1] == (CAM_A, False)
    mtx.items = []
    st.poll_once()
    assert st.status(CAM_A)["state"] == "offline" and len(writes) == 2


def test_media_status_marks_offline_after_repeated_failures():
    mtx, writes = FakeMediaMTX(), []
    st = MediaServerStatus(mtx, online_writer=lambda c, o: writes.append((c, o)), fail_threshold=3)
    mtx.items = [_path(CAM_A)]
    st.poll_once()
    mtx.fail = True
    st.poll_once()
    st.poll_once()
    assert st.status(CAM_A)["online"] and writes == [(CAM_A, True)]   # a blip does not flip it
    st.poll_once()
    s = st.status(CAM_A)
    assert not s["online"] and not s["media_server_reachable"] and writes[-1] == (CAM_A, False)
    mtx.fail = False
    st.poll_once()
    assert st.status(CAM_A)["online"] and writes[-1] == (CAM_A, True)


def test_media_status_ai_from_newest_detection():
    r = fakeredis.FakeRedis()
    mtx = FakeMediaMTX()
    mtx.items = [_path(CAM_A)]
    st = MediaServerStatus(mtx, redis_client=r, online_writer=None, wall_clock=lambda: 1000.0)
    st.poll_once()
    assert st.status(CAM_A)["ai"] == {"active": False, "fps": 0.0, "last_detection_age_seconds": None}
    r.xadd(detections_stream(CAM_A), _entry(1, ts=999.0))
    s = st.status(CAM_A)
    assert s["ai"] == {"active": True, "fps": 9.5, "last_detection_age_seconds": 1.0} and s["fps"] == 9.5
    r.xadd(detections_stream(CAM_A), _entry(2, ts=900.0))   # worker stopped long ago
    assert st.status(CAM_A)["ai"]["active"] is False and st.status(CAM_A)["fps"] == 0.0


def test_status_route_uses_media_status(app_client):
    app, client = app_client
    mtx = FakeMediaMTX()
    mtx.items = [_path(CAM_A)]
    st = MediaServerStatus(mtx, online_writer=None)
    st.poll_once()
    app.state.media_status = st
    try:
        body = client.get(f"/cameras/{CAM_A}/status", headers=bearer(USER_A)).json()
        assert client.get(f"/cameras/{CAM_B}/status", headers=bearer(USER_A)).status_code == 403
    finally:
        app.state.media_status = None
    assert body["state"] == "active" and body["source"] == "mediamtx"
