"""P1-2: recorder lifecycle (fake clock), get vs get_or_create, one ingest per camera, segment finalize."""

import json
import threading
import time

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.services.camera_service import CameraManager, CameraNotFound, ManagerClosed
from app.services.frame_hub import FrameHub
from app.services.recorder_lifecycle import RecorderLifecycle, RecorderState
from auth_helpers import CAM_A, CAM_B, DEVICE_TOKEN_A, USER_A, bearer, fake_access, install_hs256_verifier


class FakeClock:
    def __init__(self, t: float = 1000.0):
        self.t = t

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


class FakeRecorder:
    """Same lifecycle surface as StreamRecorder, no models / threads."""

    def __init__(self, camera_id, clock):
        self.camera_id = camera_id
        self.lifecycle = RecorderLifecycle(clock)
        self.hub = FrameHub(camera_id)
        self.camera_info = None
        self.frames = []
        self.idle_reasons = []
        self.stopped = 0
        self.joined = 0
        self.detached = 0
        self.flags = {}

    def on_connect(self):
        self.lifecycle.on_connect()

    def push_frame(self, data, received_at=None):
        if self.lifecycle.on_frame() is not None:
            self.frames.append(data)

    def mark_idle(self, reason):
        if self.lifecycle.go_idle():
            self.idle_reasons.append(reason)   # the real recorder finalizes its segment here
            return True
        return False

    def request_stop(self):
        if self.lifecycle.stop():
            self.stopped += 1
            self.hub.close()

    def join(self, timeout=5.0):
        self.joined += 1
        return True

    def stop(self, timeout=5.0):
        self.request_stop()
        return self.join(timeout)

    def detach_metrics(self):
        self.detached += 1

    def status(self):
        return {"state": self.lifecycle.state.value, "online": self.lifecycle.state is RecorderState.ACTIVE}

    def set_person_detection(self, enabled):
        self.flags["person"] = enabled

    def set_face_recognition(self, enabled):
        self.flags["face"] = enabled

    def update_zones(self):
        self.flags["zones"] = self.flags.get("zones", 0) + 1


class Harness:
    def __init__(self, idle_timeout=10.0, evict_after=600.0, fail_writes=0):
        self.clock = FakeClock()
        self.created = []
        self.writes = []
        self.fail_writes = fail_writes
        self.manager = CameraManager(
            None, None, recorder_factory=self._factory, idle_timeout=idle_timeout,
            evict_after=evict_after, online_writer=self._write, clock=self.clock,
        )

    def _factory(self, camera_id):
        if camera_id == "missing":
            raise CameraNotFound(camera_id)
        r = FakeRecorder(camera_id, self.clock)
        self.created.append(r)
        return r

    def _write(self, camera_id, online):
        if self.fail_writes:
            self.fail_writes -= 1
            raise ConnectionError("supabase down")
        self.writes.append((camera_id, online))


# ====================================================================== state machine

def test_lifecycle_transitions():
    clock = FakeClock()
    lc = RecorderLifecycle(clock)
    assert lc.state is RecorderState.IDLE
    assert lc.on_frame() is True                       # IDLE → ACTIVE
    assert lc.on_frame() is False                      # already ACTIVE
    clock.advance(3)
    assert lc.silent_for() == 3
    assert lc.idle_for() is None
    assert lc.go_idle() is True                        # ACTIVE → IDLE (finalize once)
    assert lc.go_idle() is False
    clock.advance(5)
    assert lc.idle_for() == 5
    assert lc.on_connect() is True                     # connect also activates
    assert lc.snapshot().last_frame_at == 1000.0       # connect is not a frame
    assert lc.stop() is True and lc.stop() is False
    assert lc.on_frame() is None and lc.on_connect() is False and lc.go_idle() is False
    assert lc.state is RecorderState.STOPPED


# ====================================================================== manager

def test_get_never_creates_and_get_or_create_creates_once():
    h = Harness()
    m = h.manager
    assert m.get(CAM_A) is None
    assert m.status(CAM_A)["state"] == "offline"
    assert h.created == []

    results = []
    threads = [threading.Thread(target=lambda: results.append(m.get_or_create(CAM_A))) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(h.created) == 1 and all(r is h.created[0] for r in results)
    assert m.get(CAM_A) is h.created[0]
    with pytest.raises(CameraNotFound):
        m.get_or_create("missing")
    assert m.all_camera_ids() == [CAM_A]


def test_disconnect_goes_idle_and_new_frame_reactivates():
    h = Harness()
    m = h.manager
    r = m.get_or_create(CAM_A)
    s = object()
    assert m.connect(CAM_A, s) == (r, None)
    assert r.lifecycle.state is RecorderState.ACTIVE
    r.push_frame(b"f1")
    assert m.disconnect(CAM_A, s) is True
    assert r.lifecycle.state is RecorderState.IDLE and r.idle_reasons == ["disconnect"]
    assert m.disconnect(CAM_A, s) is False             # second disconnect: nothing
    r.push_frame(b"f2")                                # (late frame on a new connection)
    assert r.lifecycle.state is RecorderState.ACTIVE


def test_idle_timeout_by_watchdog():
    h = Harness(idle_timeout=10)
    m = h.manager
    r = m.get_or_create(CAM_A)
    m.connect(CAM_A, object())
    r.push_frame(b"f")
    h.clock.advance(9.9)
    m.tick()
    assert r.lifecycle.state is RecorderState.ACTIVE
    h.clock.advance(0.1)
    m.tick()
    assert r.lifecycle.state is RecorderState.IDLE and r.idle_reasons == ["idle_timeout"]
    m.tick()
    assert r.idle_reasons == ["idle_timeout"]           # finalized once only
    r.push_frame(b"g")                                  # camera resumes on the same socket
    assert r.lifecycle.state is RecorderState.ACTIVE
    assert m.get(CAM_A) is r


def test_eviction_after_evict_after_without_connection():
    h = Harness(idle_timeout=10, evict_after=600)
    m = h.manager
    r = m.get_or_create(CAM_A)
    s = object()
    m.connect(CAM_A, s)
    m.disconnect(CAM_A, s)
    h.clock.advance(599)
    m.tick()
    assert m.get(CAM_A) is r and r.stopped == 0
    h.clock.advance(1)
    m.tick()
    assert m.get(CAM_A) is None
    assert (r.stopped, r.joined, r.detached) == (1, 1, 1)
    assert r.lifecycle.state is RecorderState.STOPPED
    assert m.connect(CAM_A, object()) == (None, None)  # stale reference: caller retries get_or_create
    r2 = m.get_or_create(CAM_A)
    assert r2 is not r and len(h.created) == 2


def test_silent_but_connected_camera_is_not_evicted():
    h = Harness(idle_timeout=10, evict_after=60)
    m = h.manager
    r = m.get_or_create(CAM_A)
    m.connect(CAM_A, object())
    h.clock.advance(10)
    m.tick()                                            # silent → IDLE, but the socket is still attached
    assert r.lifecycle.state is RecorderState.IDLE
    h.clock.advance(3600)
    m.tick()
    assert m.get(CAM_A) is r and r.stopped == 0


def test_second_ingest_replaces_first():
    h = Harness()
    m = h.manager
    r = m.get_or_create(CAM_A)
    s1, s2 = object(), object()
    assert m.connect(CAM_A, s1) == (r, None)
    assert m.connect(CAM_A, s2) == (r, s1)              # policy: replace the old connection
    assert m.disconnect(CAM_A, s1) is False             # the replaced handler's cleanup changes nothing
    assert r.lifecycle.state is RecorderState.ACTIVE and r.idle_reasons == []
    assert m.is_connected(CAM_A)
    assert m.disconnect(CAM_A, s2) is True
    assert r.lifecycle.state is RecorderState.IDLE


def test_stop_all_stops_everything_and_restart():
    h = Harness()
    m = h.manager
    ra, rb = m.get_or_create(CAM_A), m.get_or_create(CAM_B)
    m.connect(CAM_A, object())
    m.start()
    m.stop_all()
    assert m.all_camera_ids() == []
    assert all(r.lifecycle.state is RecorderState.STOPPED and r.stopped == 1 for r in (ra, rb))
    assert m._watchdog is not None and not m._watchdog.is_alive()
    with pytest.raises(ManagerClosed):
        m.get_or_create(CAM_A)
    m.start()                                           # lifespan of the next TestClient
    assert m.get_or_create(CAM_A) is not ra
    m.stop_all()


def test_stop_all_while_creating_does_not_leak_a_recorder():
    h = Harness()
    gate, entered = threading.Event(), threading.Event()
    slow = []

    def factory(camera_id):
        entered.set()
        gate.wait(5)
        r = FakeRecorder(camera_id, h.clock)
        slow.append(r)
        return r

    h.manager._factory = factory
    errors = []

    def create():
        try:
            h.manager.get_or_create(CAM_A)
        except ManagerClosed as e:
            errors.append(e)

    t = threading.Thread(target=create)
    t.start()
    assert entered.wait(5)
    h.manager.stop_all()
    gate.set()
    t.join(5)
    assert errors and slow[0].lifecycle.state is RecorderState.STOPPED
    assert h.manager.all_camera_ids() == []


def test_is_online_mirrors_active_state():
    h = Harness(idle_timeout=10, evict_after=60, fail_writes=1)
    m = h.manager
    r = m.get_or_create(CAM_A)
    m.connect(CAM_A, object())
    m.tick()                                            # write fails: retried next tick
    assert h.writes == []
    m.tick()
    assert h.writes == [(CAM_A, True)]
    m.tick()
    assert h.writes == [(CAM_A, True)]                  # no change, no write
    h.clock.advance(10)
    m.tick()
    assert h.writes[-1] == (CAM_A, False) and r.lifecycle.state is RecorderState.IDLE
    m.stop_all()
    assert len(h.writes) == 2


# ====================================================================== real StreamRecorder (stubbed models)

def _jpeg(color: int) -> bytes:
    ok, buf = cv2.imencode(".jpg", np.full((96, 128, 3), color, np.uint8))
    assert ok
    return buf.tobytes()


@pytest.fixture
def stub_recorder_env(tmp_path, monkeypatch):
    from app.services import streamming_service as ss

    class Dummy:
        def __init__(self, *a, **k):
            pass

        def reset(self):
            pass

    owners = {CAM_A: USER_A}
    class FakeEngine:  # shared InferenceEngine stand-in: no YOLO load
        def warmup(self):
            pass

        def cancel(self, camera_id):
            return False

    monkeypatch.setattr(ss, "get_inference_engine", lambda: FakeEngine())
    monkeypatch.setattr(ss, "ByteTrackTracker", Dummy)
    monkeypatch.setattr(ss, "RECORDINGS_PATH", str(tmp_path))
    monkeypatch.setattr(ss.CameraRepository, "get_user_id", staticmethod(lambda cid: owners.get(cid)))
    monkeypatch.setattr(ss.CameraRepository, "get_state_of_camera", staticmethod(lambda cid: None))
    return tmp_path, ss


def _wait(cond, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return True
        time.sleep(0.01)
    return False


def _meta(root):
    metas = list(root.rglob("meta.json"))
    assert len(metas) == 1
    return metas[0], json.loads(metas[0].read_text(encoding="utf-8"))


class _FakeRecordingRepo:
    """recordings table stand-in; ``fail=True`` behaves like the migration not being applied."""

    def __init__(self, fail=False):
        self.fail = fail
        self.rows = {}

    def insert(self, row):
        if self.fail:
            raise RuntimeError("relation public.recordings does not exist")
        self.rows[row["id"]] = dict(row)

    def update(self, recording_id, fields):
        if self.fail:
            raise RuntimeError("relation public.recordings does not exist")
        self.rows[recording_id].update(fields)


@pytest.mark.parametrize("db_ok", [True, False], ids=["db", "db-missing"])
def test_stream_recorder_finalizes_segment_on_idle_and_stop(stub_recorder_env, monkeypatch, db_ok):
    import av

    from app.services import recording_catalog

    root, ss = stub_recorder_env
    repo = _FakeRecordingRepo(fail=not db_ok)
    monkeypatch.setattr(recording_catalog, "_default_repo", lambda: repo)
    monkeypatch.setattr(recording_catalog, "_submit_background", lambda fn: fn())
    with pytest.raises(CameraNotFound):
        ss.StreamRecorder(CAM_B)

    rec = ss.StreamRecorder(CAM_A)
    writer = rec.segment_writer
    try:
        assert rec.person_detection_enabled is False      # no DB row data → AI off
        for i in range(6):
            rec.push_frame(_jpeg(40 * i))
            time.sleep(0.02)
        assert _wait(lambda: writer.is_open)
        rec.push_frame(b"not a jpeg")                     # decoded in the worker: dropped, no crash

        assert rec.mark_idle("disconnect") is True
        assert _wait(lambda: not writer.is_open and writer.segments_closed == 1)
        meta_path, meta = _meta(root)
        assert len(meta) == 1 and meta[0]["end"] is not None and meta[0]["ended_at"] is not None
        assert rec.status()["state"] == "idle"

        for i in range(4):                                # reconnect → new segment
            rec.push_frame(_jpeg(200))
            time.sleep(0.02)
        assert _wait(lambda: writer.is_open)
        assert rec.lifecycle.state is RecorderState.ACTIVE
        rec.push_frame(_jpeg(100))
    finally:
        assert rec.stop(timeout=5) is True
        rec.detach_metrics()
    assert not writer.is_open and writer.segments_closed == 2
    assert not any(t.is_alive() for t in rec._threads)
    assert not rec.event_sink.thread.is_alive()
    assert writer._thread is not None and not writer._thread.is_alive()
    _, meta = _meta(root)
    assert len(meta) == 2 and all(m["end"] is not None for m in meta)
    assert meta[0]["file"] != meta[1]["file"]             # same-second reconnect: no overwrite
    for m in meta:                                         # complete, readable H.264 files
        with av.open(str(meta_path.parent / m["file"])) as c:
            assert c.streams.video[0].codec_context.name == "h264"
            assert sum(1 for _ in c.decode(video=0)) > 0
    if db_ok:
        assert len(repo.rows) == 2
        assert all(r["ended_at"] and r["duration_ms"] is not None and r["size_bytes"] for r in repo.rows.values())
        assert {r["path"].split("/", 1)[1] for r in repo.rows.values()} == {m["file"] for m in meta}
    queued = rec.in_queue.qsize()
    rec.push_frame(_jpeg(1))                               # stopped: ignored
    assert rec.in_queue.qsize() == queued


def test_stream_recorder_records_raw_frames(stub_recorder_env, monkeypatch):
    """BUG-8: the mp4 gets the decoded frame, not the one with the FPS text drawn on it."""
    import av

    from app.services import recording_catalog

    root, ss = stub_recorder_env
    monkeypatch.setattr(recording_catalog, "_default_repo", lambda: _FakeRecordingRepo())
    monkeypatch.setattr(recording_catalog, "_submit_background", lambda fn: fn())
    rec = ss.StreamRecorder(CAM_A)
    published = []
    monkeypatch.setattr(rec, "_publish", lambda frame: published.append(frame.copy()))
    try:
        for _ in range(5):
            rec.push_frame(_jpeg(128))
            time.sleep(0.03)
        assert _wait(lambda: len(published) >= 3)
    finally:
        rec.stop(timeout=5)
        rec.detach_metrics()
    assert any(np.abs(f.astype(int) - 128).max() > 60 for f in published)   # FPS text drawn live
    path = next(root.rglob("*.mp4"))
    with av.open(str(path)) as c:
        frames = [f.to_ndarray(format="bgr24") for f in c.decode(video=0)]
    assert frames and all(np.abs(f.astype(int) - 128).max() < 20 for f in frames)


# ====================================================================== websocket + REST through the app

@pytest.fixture
def lifecycle_app():
    from app.main import app

    install_hs256_verifier()
    h = Harness()
    with TestClient(app) as client:
        app.state.camera_access = fake_access()
        app.state.camera_manager = h.manager
        yield app, client, h


WS_HEADERS = {"Authorization": f"Bearer {DEVICE_TOKEN_A}"}


def test_rest_routes_on_offline_camera_do_not_create_recorder(lifecycle_app, monkeypatch):
    app, client, h = lifecycle_app
    monkeypatch.setattr(app.state.restricted_zone_service, "load_zones", lambda cid: None)
    auth = bearer(USER_A)
    assert client.post(f"/cameras/{CAM_A}/features/person-detection", json={"enabled": True},
                       headers=auth).json()["live"] is False
    assert client.post(f"/cameras/{CAM_A}/features/face-recognition", json={"enabled": True},
                       headers=auth).json()["live"] is False
    assert client.post("/update_zone", json={"camera_id": CAM_A}, headers=auth).json() == {"status": "ok", "live": False}
    r = client.get(f"/cameras/{CAM_A}/status", headers=auth)
    assert r.status_code == 200 and r.json()["state"] == "offline" and r.json()["online"] is False
    assert client.get(f"/cameras/{CAM_A}/status", headers=bearer("22222222-2222-4222-8222-222222222222")).status_code == 403
    assert h.created == [] and h.manager.all_camera_ids() == []

    # Once the camera is connected the same calls reach the recorder.
    rec = h.manager.get_or_create(CAM_A)
    assert client.post("/update_zone", json={"camera_id": CAM_A}, headers=auth).json()["live"] is True
    assert rec.flags["zones"] == 1


def test_ws_ingest_lifecycle_and_replacement(lifecycle_app):
    app, client, h = lifecycle_app
    auth = bearer(USER_A)
    with client.websocket_connect(f"/ws_camera/{CAM_A}", headers=WS_HEADERS) as ws1:
        ws1.send_bytes(b"jpeg-1")
        assert _wait(lambda: h.created and h.created[0].frames == [b"jpeg-1"])
        rec = h.created[0]
        assert client.get(f"/cameras/{CAM_A}/status", headers=auth).json()["state"] == "active"

        with client.websocket_connect(f"/ws_camera/{CAM_A}", headers=WS_HEADERS) as ws2:
            # The old connection is closed with 4409; the recorder is shared, not re-created.
            msg = ws1.receive()
            assert msg["type"] == "websocket.close" and msg["code"] == 4409
            ws2.send_bytes(b"jpeg-2")
            assert _wait(lambda: rec.frames[-1:] == [b"jpeg-2"])
            assert len(h.created) == 1
        # ws2 (the current one) closed → IDLE, segment finalized
        assert _wait(lambda: rec.lifecycle.state is RecorderState.IDLE)
        assert rec.idle_reasons == ["disconnect"]
    # ws1's own cleanup (it was replaced) does not change anything
    assert rec.idle_reasons == ["disconnect"]
    assert not h.manager.is_connected(CAM_A)


def test_ws_unknown_camera_closes_with_4404(lifecycle_app):
    app, client, h = lifecycle_app
    h.manager._factory = lambda cid: (_ for _ in ()).throw(CameraNotFound(cid))
    with pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect(f"/ws_camera/{CAM_A}", headers=WS_HEADERS) as ws:
            ws.receive_bytes()
    assert exc.value.code == 4404
