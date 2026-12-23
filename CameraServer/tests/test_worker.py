"""P2-2: CameraPipeline (fake source / sink), Redis message formats, fakeredis publishing, control
messages applied by the worker, MediaMTX discovery, RTSP reader reconnects, worker HTTP endpoints."""

import json
import os
import subprocess
import sys
import threading
import time
import types
import urllib.error
import urllib.request
from concurrent.futures import Future
from datetime import datetime, timezone
from pathlib import Path

import fakeredis
import numpy as np
import pytest

from app.ai.trackers.track import Track
from app.messaging import schemas
from app.messaging.redis_bus import (
    ControlPublisher, ControlSubscriber, NullControlPublisher, RedisDetectionSink, StreamEventSink, StreamPublisher,
)
from app.pipeline.camera_pipeline import CameraPipeline
from app.pipeline.rtsp_source import RtspFrameSource, redact_url
from app.pipeline.sinks import ResultSink
from app.pipeline.sources import FrameSource, QueueFrameSource
from app.pipeline.types import FrameResult, SourceFrame, TrackResult
from app.services.event_sink import EventSink, IntrusionEvent
from app.worker.discovery import MediaMTXClient, camera_id_from_path, path_is_ready, rtsp_url
from app.worker.service import FR, PD, CameraUnknown, WorkerService

CAM = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
CAM2 = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
USER = "11111111-1111-4111-8111-111111111111"
LEFT_HALF = {"id": "z1", "name": "left", "polygon_points": [[0, 0], [0.5, 0], [0.5, 1.01], [0, 1.01]]}


def wait_for(cond, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return True
        time.sleep(0.01)
    return cond()


# =============================================================================== fakes

class FakeEngine:
    def __init__(self, boxes=((100, 50, 300, 350),)):
        self.boxes = list(boxes)
        self.calls = 0
        self.cancelled = 0

    def warmup(self):
        pass

    def submit(self, camera_id, frame, ts=None):
        self.calls += 1
        fut = Future()
        fut.set_result(types.SimpleNamespace(
            detections=[{"bbox": b, "conf": 0.9, "cls": 0} for b in self.boxes]))
        return fut

    def cancel(self, camera_id):
        self.cancelled += 1
        return False


class FakeTracker:
    def __init__(self, **kwargs):
        self.resets = 0

    def update(self, detections):
        return [Track(i + 1, tuple(d["bbox"]), d["conf"], 0) for i, d in enumerate(detections)]

    def reset(self):
        self.resets += 1


class FakeFaceWorker:
    def __init__(self):
        self.jobs = []

    def submit(self, job):
        self.jobs.append(job)
        return True


class ListSource(FrameSource):
    def __init__(self, frames=()):
        self.frames = list(frames)
        self.closed = threading.Event()
        self.started = False

    def start(self):
        self.started = True

    def read(self, timeout, latest=False):
        if self.frames:
            return self.frames.pop(0)
        self.closed.wait(min(timeout, 0.02))
        return None

    def close(self):
        self.closed.set()


class CollectSink(ResultSink):
    def __init__(self):
        self.results = []
        self.closed = False

    def publish(self, result):
        self.results.append(result)

    def close(self):
        self.closed = True


class CollectEvents(EventSink):
    def __init__(self):
        self.events = []
        self.started = self.stopped = False

    def emit(self, event):
        self.events.append(event)
        return True

    def start(self):
        self.started = True

    def request_stop(self):
        self.stopped = True


def frame(value=0, w=640, h=360):
    return np.full((h, w, 3), value, np.uint8)


def make_pipeline(source=None, sinks=None, events=None, engine=None, **kw):
    kw.setdefault("person_detection", True)
    p = CameraPipeline(CAM, USER, source=source or ListSource(), sinks=sinks if sinks is not None else [CollectSink()],
                       event_sink=events if events is not None else CollectEvents(),
                       inference_engine=engine or FakeEngine(), face_worker=FakeFaceWorker(),
                       tracker_factory=FakeTracker, frame_skip=kw.pop("frame_skip", 1), **kw)
    p.intrusion_mgr.hold_seconds = 0.0
    return p


# =============================================================================== CameraPipeline

def test_pipeline_process_tracks_zones_events_and_identity_labels():
    events = CollectEvents()
    p = make_pipeline(events=events, zones=[LEFT_HALF])
    r1 = p.process(frame(), 100.0, True, False)
    assert r1.ai and r1.detect and r1.seq == 0 and (r1.width, r1.height) == (640, 360)
    (t,) = r1.tracks
    assert t.track.track_id == 1 and t.zones == ["z1"] and t.label == "FR-OFF" and t.identity is None
    assert events.events == []                       # entered the zone: dwell timer starts
    r2 = p.process(frame(), 100.1, True, False)
    assert len(events.events) == 1 and r2.seq == 1
    ev = events.events[0]
    assert ev.zone_ids == ["z1"] and ev.user_id == USER and ev.frame is not None   # raw frame copied

    p.set_zones([])                                  # e.g. from the control thread
    r3 = p.process(frame(), 100.2, True, False)
    assert r3.tracks[0].zones == []

    r4 = p.process(frame(), 100.3, True, True)       # FR on, empty gallery → Unknown, no face job
    assert r4.tracks[0].label == "Unknown" and p.face_worker.jobs == []

    off = p.process(frame(), 100.4, False, False)    # AI switched off: no tracks, tracker reset
    assert not off.ai and off.tracks == [] and p.tracker.resets == 1


def test_pipeline_frame_skip_reuses_tracks_and_zone_rescale_on_resolution_change():
    engine = FakeEngine()
    p = make_pipeline(engine=engine, frame_skip=2, zones=[LEFT_HALF])
    assert p.process(frame(), 1.0, True, False).detect
    r = p.process(frame(), 1.1, True, False)
    assert not r.detect and len(r.tracks) == 1 and engine.calls == 1
    # 1280x720: the same normalised zone is rescaled; box (100..300) is still in the left half
    big = p.process(frame(w=1280, h=720), 1.2, True, False)
    assert p._zones_size == (720, 1280) and big.tracks[0].zones == ["z1"]


def test_pipeline_thread_reads_source_publishes_and_stops_cleanly():
    frames = [SourceFrame(frame(i), 10.0 + i, time.monotonic()) for i in range(5)]
    source, sink, events = ListSource(frames), CollectSink(), CollectEvents()
    p = make_pipeline(source=source, sinks=[sink], events=events, zones=[LEFT_HALF])
    p.start()
    try:
        assert wait_for(lambda: len(sink.results) == 5)
        assert [r.ts for r in sink.results] == [10.0, 11.0, 12.0, 13.0, 14.0]
        assert source.started and events.started
    finally:
        assert p.stop(timeout=3) is True
    assert sink.closed and events.stopped and source.closed.is_set() and not p.is_alive()
    assert p.inference.cancelled >= 1


def test_pipeline_survives_a_failing_sink():
    class Boom(ResultSink):
        def publish(self, result):
            raise RuntimeError("redis down")

    good = CollectSink()
    p = make_pipeline(source=ListSource([SourceFrame(frame(), 1.0)]), sinks=[Boom(), good])
    p.start()
    try:
        assert wait_for(lambda: len(good.results) == 1)
    finally:
        p.stop(timeout=3)


def test_queue_source_drop_oldest_latest_and_clear():
    import cv2

    src = QueueFrameSource(CAM, maxsize=2)
    jpeg = lambda v: cv2.imencode(".jpg", frame(v, 32, 16))[1].tobytes()  # noqa: E731
    for i, v in enumerate((10, 100, 200)):
        src.push(jpeg(v), float(i))
    assert src.queue.qsize() == 2                       # oldest dropped
    sf = src.read(0.1, latest=True)                     # newest only
    assert sf.ts == 2.0 and abs(int(sf.frame.mean()) - 200) < 5 and src.queue.qsize() == 0
    src.push(b"not a jpeg", 3.0)
    assert src.read(0.1) is None                        # undecodable → None, no exception
    src.push(jpeg(1), 4.0)
    assert src.clear() == 1 and src.read(0.01) is None
    src.close()
    assert src.read(1.0) is None                        # close() wakes a reader


# =============================================================================== message formats

def _result():
    tracks = [TrackResult(Track(7, (64, 36, 320, 360), 0.876, 0), "Alice", "Alice", 0.81, ["z1", "z2"]),
              TrackResult(Track(8, (0, 0, 64, 72), 0.5, 0), "Recognizing...", None, 0.0, [])]
    return FrameResult(CAM, frame(), 1700000000.1234, 42, ai=True, detect=True, fps=14.94, tracks=tracks)


def test_detections_round_trip_normalised_boxes():
    fields = schemas.encode_detections(_result())
    assert all(isinstance(v, str) for v in fields.values())
    # Redis hands bytes back unless decode_responses=True
    out = schemas.decode_detections({k.encode(): v.encode() for k, v in fields.items()})
    assert out["v"] == 1 and out["ts"] == pytest.approx(1700000000.123) and (out["w"], out["h"]) == (640, 360)
    assert out["seq"] == 42 and out["detect"] is True and out["fps"] == pytest.approx(14.9)
    t = out["tracks"][0]
    assert t == {"id": 7, "bbox_norm": [0.1, 0.1, 0.5, 1.0], "score": 0.876, "label": "Alice",
                 "identity": "Alice", "identity_score": 0.81, "zones": ["z1", "z2"]}
    assert out["tracks"][1]["identity"] is None
    with pytest.raises(schemas.MessageError):
        schemas.decode_detections({"ts": "x"})


def _event(**kw):
    now = datetime(2026, 12, 23, 10, 0, 0, tzinfo=timezone.utc)
    base = dict(camera_id=CAM, user_id=USER, track_id=5, zone_ids=["8d2b7f0e-2c1d-4c8e-9a51-0b0c1d2e3f40"],
                zone_names=["gate"], identity_name="Alice", identity_score=0.9, started_at=now, detected_at=now,
                bbox=(1, 2, 30, 40), snapshot_path=f"{CAM}/2026-12-23/170000_000_abcd1234.jpg")
    base.update(kw)
    return IntrusionEvent(**base)


def test_event_round_trip():
    ev = _event()
    fields = schemas.encode_event(ev)
    assert fields["event_id"] == ev.id and fields["snapshot_path"] == ev.snapshot_path
    back = schemas.decode_event(fields)
    assert back.id == ev.id and back.camera_id == CAM and back.user_id == USER and back.track_id == 5
    assert back.zone_ids == ev.zone_ids and back.zone_names == ["gate"] and back.identity_name == "Alice"
    assert back.started_at == ev.started_at and back.detected_at == ev.detected_at and back.bbox == (1, 2, 30, 40)
    assert back.snapshot_path == ev.snapshot_path and back.frame is None
    assert back.to_row() == ev.to_row()
    with pytest.raises(schemas.MessageError):
        schemas.decode_event({"event_id": "x", "payload": "{"})


def test_control_message_round_trip_and_validation():
    for msg in (schemas.zones_updated(CAM, [LEFT_HALF]), schemas.zones_updated(CAM),
                schemas.embeddings_updated(CAM),
                schemas.features_changed(CAM, person_detection=True, face_recognition=False)):
        back = schemas.ControlMessage.decode(msg.encode().encode())
        assert (back.type, back.camera_id, back.data) == (msg.type, msg.camera_id, msg.data)
        assert back.ts == pytest.approx(msg.ts, abs=1e-3)
    assert schemas.features_changed(CAM, face_recognition=True).data == {"face_recognition_enabled": True}
    bad = ['nope', '[]', '{"type": "reboot", "camera_id": "x"}', '{"type": "zones_updated"}',
           '{"type": "features_changed", "camera_id": "x", "person_detection_enabled": "yes"}',
           '{"type": "zones_updated", "camera_id": "x", "zones": {}}']
    for raw in bad:
        with pytest.raises(schemas.MessageError):
            schemas.ControlMessage.decode(raw)


# =============================================================================== fakeredis publishing

def test_stream_publisher_xadd_with_maxlen_trimming():
    r = fakeredis.FakeRedis()
    pub = StreamPublisher(r, maxlen=10, buffer_size=5000, batch_size=500)
    sink = RedisDetectionSink(pub, CAM)
    res = _result()
    for _ in range(2000):
        sink.publish(res)
    while pub.flush_once():
        pass
    n = r.xlen(f"detections:{CAM}")
    # MAXLEN ~ trims whole stream nodes (approximate), so the length stays bounded near maxlen
    assert 10 <= n <= 110
    _, fields = r.xrevrange(f"detections:{CAM}", count=1)[0]
    assert schemas.decode_detections(fields)["tracks"][0]["id"] == 7

    off = FrameResult(CAM, frame(), 1.0, 0, ai=False, detect=False, fps=0.0)
    sink.publish(off)                                    # AI off: nothing to publish
    assert pub.pending() == 0


def test_stream_publisher_background_thread_buffer_and_redis_outage():
    class Flaky:
        def __init__(self):
            self.real = fakeredis.FakeRedis()
            self.down = True

        def pipeline(self, transaction=False):
            if self.down:
                import redis

                raise redis.ConnectionError("down")
            return self.real.pipeline(transaction=transaction)

    client = Flaky()
    pub = StreamPublisher(client, maxlen=100, buffer_size=3, backoff_initial=0.01, backoff_max=0.02)
    for i in range(5):
        pub.submit("detections:x", {"i": str(i)}, time.time())
    assert pub.pending() == 3                            # bounded buffer: oldest dropped
    pub.start()
    try:
        assert wait_for(lambda: pub.connected is False)
        client.down = False
        pub.submit("detections:x", {"i": "new"}, time.time())
        assert wait_for(lambda: client.real.xlen("detections:x") >= 1 and pub.connected)
    finally:
        assert pub.stop(timeout=2)


def test_stream_event_sink_snapshot_then_xadd_only(tmp_path):
    from app.services import file_service

    r = fakeredis.FakeRedis()
    saved = []

    def writer(frm, camera_id, event_id, when):
        rel = f"{camera_id}/2026-12-23/x_{event_id[:8]}.jpg"
        saved.append(rel)
        return str(tmp_path / "x.jpg"), rel

    sink = StreamEventSink(CAM, r, maxlen=100, snapshot_writer=writer)
    ev = _event(snapshot_path=None, frame=frame(9))
    assert sink.process(ev) is True
    ((_, fields),) = r.xrange("events")
    back = schemas.decode_event(fields)
    assert back.id == ev.id and back.snapshot_path == saved[0]
    assert ev.frame is None and ev.snapshot_path == saved[0]
    assert not hasattr(sink, "bridge")                     # P2-3: no in-process delivery any more
    # the notifier group exists before the first entry, so the consumer gets it even if it never ran
    ((group,),) = [[g for g in r.xinfo_groups("events")]]
    assert group["name"] in (b"notifier", "notifier") and group["pending"] == 0
    assert file_service  # module importable (default writer)

    class Down:
        def xgroup_create(self, *a, **k):
            import redis

            raise redis.ConnectionError("down")

        xadd = xgroup_create

    sink2 = StreamEventSink(CAM, Down(), snapshot_writer=writer, attempts=2, retry_initial=0.01)
    assert sink2.process(_event(frame=frame())) is False   # stream failed: event lost, counted


def test_stream_event_sink_retries_until_redis_is_back():
    import redis

    r = fakeredis.FakeRedis()

    class Flaky:
        def __init__(self):
            self.fails = 3

        def xgroup_create(self, *a, **k):
            return r.xgroup_create(*a, **k)

        def xadd(self, *a, **k):
            if self.fails:
                self.fails -= 1
                raise redis.ConnectionError("down")
            return r.xadd(*a, **k)

    sink = StreamEventSink(CAM, Flaky(), snapshot_writer=lambda *a: ("p", "rel.jpg"), retry_initial=0.01)
    assert sink.process(_event(frame=frame())) is True     # attempts=None: retried until it worked
    assert r.xlen("events") == 1


def test_stream_event_sink_thread_lifecycle():
    r = fakeredis.FakeRedis()
    sink = StreamEventSink(CAM, r, snapshot_writer=lambda *a: ("p", "rel.jpg"))
    sink.start()
    assert sink.emit(_event(frame=frame()))
    assert wait_for(lambda: r.xlen("events") == 1)
    sink.request_stop()
    assert sink.join(2) and not sink.thread.is_alive()
    assert sink.emit(_event()) is False


def test_local_event_sink_attaches_upstream_snapshot(tmp_path):
    from app.services.event_sink import LocalEventSink

    (tmp_path / CAM).mkdir()
    (tmp_path / CAM / "s.jpg").write_bytes(b"jpg")
    sent = {}

    class Notifier:
        def __init__(self, stop_event=None):
            pass

        def notify(self, accounts, subject, body, image_path):
            sent["image"] = image_path
            return {}

        def close(self):
            pass

    class Repo:
        @staticmethod
        def insert(row):
            pass

        @staticmethod
        def update_notify_status(event_id, status):
            pass

    accounts = types.SimpleNamespace(get=lambda uid: [])
    sink = LocalEventSink(CAM, notifier_factory=Notifier, accounts=accounts, repository=Repo,
                          snapshot_root=str(tmp_path))
    sink.process(_event(snapshot_path=f"{CAM}/s.jpg"))
    assert sent["image"] == str(tmp_path / CAM / "s.jpg")


# =============================================================================== control messages

class FakePipeline:
    def __init__(self, camera_id, flags):
        self.camera_id = camera_id
        self.flags = dict(flags)
        self.zones = None
        self.gallery = None
        self.started = self.stopped = self.detached = False
        self.alive = True

    def start(self):
        self.started = True

    def request_stop(self):
        self.stopped = True
        self.alive = False

    def join(self, timeout=5.0):
        return True

    def is_alive(self):
        return self.alive

    def detach_metrics(self):
        self.detached = True

    def set_zones(self, zones):
        self.zones = zones

    def set_gallery(self, gallery):
        self.gallery = gallery

    def set_person_detection(self, enabled):
        self.flags[PD] = enabled
        if not enabled:
            self.flags[FR] = False

    def set_face_recognition(self, enabled):
        self.flags[FR] = enabled and self.flags.get(PD, False)


class FakeDiscovery:
    def __init__(self, cameras=()):
        self.cameras = set(cameras)
        self.fail = False

    def ready_cameras(self):
        if self.fail:
            raise ConnectionError("mediamtx down")
        return set(self.cameras)


def make_service(db_flags=None, unknown=(), **kw):
    db_flags = db_flags if db_flags is not None else {}
    created, online_writes = [], []

    def factory(cid, flags):
        if cid in unknown:
            raise CameraUnknown(cid)
        p = FakePipeline(cid, flags)
        created.append(p)
        return p

    svc = WorkerService(
        discovery=kw.pop("discovery", FakeDiscovery()),
        pipeline_factory=factory,
        flags_reader=lambda cid: db_flags.get(cid),
        zone_loader=lambda cid: [{"id": "db-zone"}],
        gallery_loader=lambda cid: f"gallery-{cid[:4]}",
        online_writer=lambda cid, online: online_writes.append((cid, online)),
        restart_backoff=0.0,
        **kw,
    )
    return svc, created, online_writes


def test_discovery_starts_and_stops_pipelines():
    disc = FakeDiscovery({CAM, CAM2})
    svc, created, writes = make_service({CAM: {PD: True, FR: True}, CAM2: {PD: False}}, discovery=disc)
    svc.tick()
    assert set(svc.pipelines) == {CAM} and created[0].started and created[0].flags == {PD: True, FR: True}
    assert svc.online == {CAM, CAM2} and sorted(writes) == [(CAM, True), (CAM2, True)]

    disc.fail = True                     # MediaMTX restarting: keep what runs
    svc.tick()
    assert set(svc.pipelines) == {CAM}

    disc.fail = False
    disc.cameras = {CAM2}                # CAM went offline
    svc.tick()
    assert svc.pipelines == {} and created[0].stopped and created[0].detached
    assert (CAM, False) in writes


def test_crashed_pipeline_is_restarted_and_unknown_camera_ignored():
    svc, created, _ = make_service({CAM: {PD: True}, CAM2: {PD: True}}, unknown={CAM2},
                                   discovery=FakeDiscovery({CAM, CAM2}))
    svc.tick()
    assert set(svc.pipelines) == {CAM} and svc.unknown == {CAM2}
    created[0].alive = False             # thread died
    svc.tick()
    assert len(created) == 2 and svc.pipelines[CAM] is created[1]


def test_control_messages_applied_by_the_worker():
    disc = FakeDiscovery({CAM})
    svc, created, _ = make_service({CAM: {PD: False}}, discovery=disc)
    svc.tick()
    assert svc.pipelines == {}

    svc.handle_control(schemas.features_changed(CAM, person_detection=True))
    (p,) = created
    assert svc.pipelines == {CAM: p} and p.flags[PD] is True and p.flags[FR] is False
    svc.handle_control(schemas.features_changed(CAM, face_recognition=True))
    assert p.flags[FR] is True and svc.flags[CAM][FR] is True

    svc.handle_control(schemas.zones_updated(CAM, [LEFT_HALF]))
    assert p.zones == [LEFT_HALF]                         # zones carried by the message
    svc.handle_control(schemas.zones_updated(CAM))
    assert p.zones == [{"id": "db-zone"}]                 # reloaded when the message has none
    svc.handle_control(schemas.embeddings_updated(CAM))
    assert p.gallery == f"gallery-{CAM[:4]}"

    svc.handle_control(schemas.features_changed(CAM, person_detection=False))
    assert svc.pipelines == {} and p.stopped and svc.flags[CAM] == {PD: False, FR: False}
    svc.handle_control(schemas.features_changed(CAM2, person_detection=True))   # offline: ignored
    assert svc.pipelines == {} and CAM2 not in svc.flags


def test_resync_reloads_flags_zones_and_gallery():
    db = {CAM: {PD: True}}
    svc, created, _ = make_service(db, discovery=FakeDiscovery({CAM}))
    svc.tick()
    db[CAM] = {PD: True, FR: True}
    svc.resync()
    p = created[0]
    assert p.flags[FR] is True and p.zones == [{"id": "db-zone"}] and p.gallery is not None


def test_control_messages_through_fakeredis_pubsub():
    server = fakeredis.FakeServer()
    api_side = ControlPublisher(fakeredis.FakeRedis(server=server))
    svc, created, _ = make_service({CAM: {PD: True}}, discovery=FakeDiscovery({CAM}))
    svc.tick()
    resyncs = []
    sub = ControlSubscriber(fakeredis.FakeRedis(server=server), svc.handle_control,
                            on_subscribed=lambda: resyncs.append(1), poll_seconds=0.05)
    sub.start()
    try:
        assert wait_for(lambda: sub.connected and resyncs)
        t0 = time.monotonic()
        assert api_side.publish(schemas.zones_updated(CAM, [LEFT_HALF])) == 1
        assert wait_for(lambda: created[0].zones == [LEFT_HALF])
        assert time.monotonic() - t0 < 1.0
        fakeredis.FakeRedis(server=server).publish("control", "garbage")     # ignored, thread survives
        api_side.publish(schemas.embeddings_updated(CAM))
        assert wait_for(lambda: created[0].gallery is not None)
    finally:
        assert sub.stop(timeout=3)
    assert NullControlPublisher().publish(schemas.embeddings_updated(CAM)) == 0


def test_control_publisher_reports_redis_failure():
    class Down:
        def publish(self, *a):
            import redis

            raise redis.ConnectionError("down")

        def ping(self):
            import redis

            raise redis.ConnectionError("down")

    pub = ControlPublisher(Down())
    assert pub.publish(schemas.embeddings_updated(CAM)) == -1 and pub.ping() is False


# =============================================================================== MediaMTX discovery

class FakeResponse:
    def __init__(self, body, status=200):
        self.body, self.status = body, status

    def raise_for_status(self):
        if self.status >= 400:
            raise RuntimeError(f"HTTP {self.status}")

    def json(self):
        return self.body


class FakeSession:
    def __init__(self, pages):
        self.pages = pages
        self.calls = []

    def get(self, url, params=None, auth=None, timeout=None):
        self.calls.append((url, dict(params or {}), auth))
        return FakeResponse(self.pages[params["page"]])


def test_mediamtx_client_lists_ready_camera_paths_across_pages():
    pages = [
        {"pageCount": 2, "items": [{"name": f"cam/{CAM.upper()}", "ready": True},
                                   {"name": f"cam/{CAM2}", "ready": False}]},
        {"pageCount": 2, "items": [{"name": "other/path", "ready": True},
                                   {"name": "cam/cccccccc-cccc-4ccc-8ccc-cccccccccccc", "available": True}]},
    ]
    session = FakeSession(pages)
    client = MediaMTXClient("http://mediamtx:9997/", "internal", "pw", session=session)
    assert client.ready_cameras() == {CAM, "cccccccc-cccc-4ccc-8ccc-cccccccccccc"}
    assert session.calls[0][0] == "http://mediamtx:9997/v3/paths/list" and session.calls[0][2] == ("internal", "pw")
    assert [c[1]["page"] for c in session.calls] == [0, 1]
    assert camera_id_from_path("cam/not-a-uuid") is None and path_is_ready({}) is False


def test_discovery_drives_worker_with_fake_mediamtx_api():
    pages = [{"pageCount": 1, "items": [{"name": f"cam/{CAM}", "ready": True}]}]
    session = FakeSession(pages)
    svc, created, _ = make_service({CAM: {PD: True}},
                                   discovery=MediaMTXClient("http://m:9997", session=session))
    svc.tick()
    assert set(svc.pipelines) == {CAM}
    pages[0] = {"pageCount": 1, "items": []}
    svc.tick()
    assert svc.pipelines == {} and created[0].stopped


def test_rtsp_url_and_redaction():
    url = rtsp_url("rtsp://mediamtx:8554", CAM, "internal", "p@ss:/w")
    assert url == f"rtsp://internal:p%40ss%3A%2Fw@mediamtx:8554/cam/{CAM}"
    assert rtsp_url("rtsp://127.0.0.1:8554/", CAM) == f"rtsp://127.0.0.1:8554/cam/{CAM}"
    assert "p%40ss" not in redact_url(url) and redact_url(url).startswith("rtsp://***@mediamtx")


# =============================================================================== RTSP reader

class FakeAvFrame:
    def __init__(self, t, value):
        self.time = t
        self.value = value

    def to_ndarray(self, format):
        assert format == "bgr24"
        return np.full((4, 4, 3), self.value, np.uint8)


class FakeContainer:
    def __init__(self, frames, gate=None):
        self.frames = frames
        self.gate = gate
        self.streams = types.SimpleNamespace(video=[object()])
        self.closed = False

    def demux(self, stream):
        for f in self.frames:
            if self.gate is not None:
                self.gate.wait(0.05)
            yield types.SimpleNamespace(decode=lambda f=f: [f])

    def close(self):
        self.closed = True


def test_rtsp_source_latest_frame_pts_to_wallclock_and_reconnect():
    opened = []
    release = threading.Event()

    class OpenAfterFrames(FakeContainer):
        def demux(self, stream):
            yield from super().demux(stream)
            release.wait(2)                               # stream stays open until released

    def opener(url, options, timeout):
        opened.append((url, options, timeout))
        if len(opened) == 2:
            return OpenAfterFrames([FakeAvFrame(5.0, 1), FakeAvFrame(5.1, 2), FakeAvFrame(5.2, 3)])
        raise OSError("connection refused")              # MediaMTX not ready / gone

    # arrivals of pts 5.0 / 5.1 / 5.2: the first one 0.4 s late (probing), then on time
    arrivals = iter([1000.9, 1000.6, 1000.7])
    src = RtspFrameSource(CAM, "rtsp://u:secret@m:8554/cam/x", opener=opener, clock=lambda: next(arrivals, 2000.0),
                          backoff_initial=0.01, backoff_max=0.02, read_timeout=1.0)
    src.start()
    try:
        assert wait_for(lambda: src._seq == 3)
        assert opened[0][1]["rtsp_transport"] == "tcp" and opened[0][2] == (10.0, 1.0)
        sf = src.read(1.0)
        # newest frame; PTS mapped with the least-delayed arrival (not the late first one): never in the future
        assert int(sf.frame[0, 0, 0]) == 3 and sf.ts == pytest.approx(1000.7)
        assert src.connected and src.connections == 1
        release.set()                                     # stream ends → reconnect attempts with backoff
        assert wait_for(lambda: len(opened) >= 4 and not src.connected)
        assert src.failures >= 3
    finally:
        release.set()
        src.close()
        assert src.join(2.0)
    assert src.read(0.01) is None


def test_rtsp_source_keeps_only_the_newest_frame():
    from app.core.metrics import FRAMES_DROPPED

    release = threading.Event()

    def opener(url, options, timeout):
        frames = [FakeAvFrame(i / 15, i) for i in range(5)]

        class C(FakeContainer):
            def demux(self, stream):
                yield from super().demux(stream)
                release.wait(2)                          # stream stays open, no more frames

        return C(frames)

    before = FRAMES_DROPPED.labels(CAM2, "source_replaced")._value.get()
    src = RtspFrameSource(CAM2, "rtsp://m/cam/x", opener=opener)
    src.start()
    try:
        assert wait_for(lambda: src._seq == 5)
        sf = src.read(1.0)
        assert int(sf.frame[0, 0, 0]) == 4                # newest frame only
        assert FRAMES_DROPPED.labels(CAM2, "source_replaced")._value.get() - before == 4
        assert src.read(0.05) is None                     # nothing new
    finally:
        release.set()
        src.close()
        src.join(2.0)


# =============================================================================== worker process

def test_worker_modules_do_not_import_fastapi():
    code = ("import sys, app.worker.main, app.worker.service, app.worker.discovery, app.worker.http, "
            "app.messaging.redis_bus, app.pipeline.camera_pipeline, app.pipeline.rtsp_source; "
            "from app.worker.main import build_pipeline_factory; "
            "bad = [m for m in ('fastapi', 'starlette') if m in sys.modules]; "
            "print(bad); sys.exit(1 if bad else 0)")
    env = {**os.environ, "SUPABASE_URL": "http://localhost:54321", "SUPABASE_KEY": "x", "PYTHONUTF8": "1"}
    out = subprocess.run([sys.executable, "-c", code], cwd=str(Path(__file__).resolve().parents[1]),
                         env=env, capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stdout + out.stderr


def test_worker_main_refuses_to_start_without_redis(monkeypatch):
    from app.core.config import settings
    from app.worker import main as worker_main

    monkeypatch.setattr(settings, "redis_url", None)
    assert worker_main.main() == 2


def test_worker_http_healthz_and_metrics_token():
    from app.worker.http import HealthServer

    state = {"ok": True}
    srv = HealthServer("127.0.0.1", 0, lambda: (state["ok"], {"status": "ok" if state["ok"] else "stalled"}),
                       metrics_token="tok")
    srv.start()
    base = f"http://127.0.0.1:{srv.port}"
    try:
        with urllib.request.urlopen(f"{base}/healthz", timeout=3) as r:
            assert r.status == 200 and json.loads(r.read())["status"] == "ok"
        state["ok"] = False
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(f"{base}/healthz", timeout=3)
        assert e.value.code == 503
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(f"{base}/metrics", timeout=3)
        assert e.value.code == 401
        req = urllib.request.Request(f"{base}/metrics", headers={"Authorization": "Bearer tok"})
        with urllib.request.urlopen(req, timeout=3) as r:
            assert b"worker_pipelines" in r.read()
    finally:
        srv.stop()


# =============================================================================== API side

@pytest.fixture
def api_client(monkeypatch):
    from fastapi.testclient import TestClient

    from app.database.repositories.restricted_zone_repository import RestrictedZoneRepository
    from app.main import app
    from auth_helpers import install_hs256_verifier
    from test_auth import FakeCameraManager, fake_access

    monkeypatch.setattr(RestrictedZoneRepository, "get_by_camera_id", staticmethod(lambda cid: [LEFT_HALF]))
    install_hs256_verifier()
    server = fakeredis.FakeServer()
    with TestClient(app) as client:
        app.state.camera_access = fake_access()
        app.state.camera_manager = FakeCameraManager()
        app.state.control_bus = ControlPublisher(fakeredis.FakeRedis(server=server))
        sub = fakeredis.FakeRedis(server=server).pubsub(ignore_subscribe_messages=True)
        sub.subscribe("control")
        sub.get_message(timeout=0.1)
        yield app, client, sub
    sub.close()


def _next_control(sub):
    for _ in range(20):
        msg = sub.get_message(timeout=0.1)
        if msg:
            return schemas.ControlMessage.decode(msg["data"])
    return None


def test_api_publishes_control_messages(api_client):
    from auth_helpers import CAM_A, USER_A, bearer

    app, client, sub = api_client
    r = client.post("/update_zone", json={"camera_id": CAM_A}, headers=bearer(USER_A))
    assert r.status_code == 200 and r.json()["live"] is True          # a worker (our subscriber) got it
    msg = _next_control(sub)
    assert msg.type == "zones_updated" and msg.camera_id == CAM_A and msg.data["zones"] == [LEFT_HALF]

    r = client.post(f"/cameras/{CAM_A}/features/person-detection", json={"enabled": True}, headers=bearer(USER_A))
    assert r.status_code == 200 and r.json()["live"] is True
    msg = _next_control(sub)
    assert msg.type == "features_changed" and msg.data == {"person_detection_enabled": True}

    r = client.post(f"/cameras/{CAM_A}/features/face-recognition", json={"enabled": False}, headers=bearer(USER_A))
    assert _next_control(sub).data == {"face_recognition_enabled": False}


def test_api_refuses_websocket_ingest_in_media_server_mode(api_client, monkeypatch):
    from starlette.websockets import WebSocketDisconnect

    from app.core.config import settings
    from auth_helpers import CAM_A, DEVICE_TOKEN_A

    app, client, _ = api_client
    monkeypatch.setattr(settings, "pipeline_mode", "media_server")
    with pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect(f"/ws_camera/{CAM_A}", headers={"Authorization": f"Bearer {DEVICE_TOKEN_A}"}):
            pass
    assert exc.value.code == 4410 and app.state.camera_manager.recorders == {}
