"""Shared InferenceEngine (P1-5) with a fake detector: routing, latest-only, batching, fairness, shutdown."""

import threading
import time
from collections import Counter
from concurrent.futures import CancelledError

import numpy as np
import pytest

from app.ai.inference_engine import EngineClosed, InferenceEngine, InferenceResult, create_detector


def frame_of(value: int) -> np.ndarray:
    return np.full((8, 8, 3), value, np.uint8)


class FakeDetector:
    """Returns one detection per frame whose conf encodes the frame's pixel value.

    ``gate``: if set, every call first waits for it (lets a test hold the scheduler busy).
    """

    def __init__(self, max_batch=8, delay=0.0, gate=None, fail_on=None):
        self.max_batch = max_batch
        self.delay = delay
        self.gate = gate
        self.fail_on = fail_on
        self.batches: list[list[int]] = []
        self.calls = 0
        self.in_call = threading.Event()
        self.lock = threading.Lock()

    def detect_batch(self, frames):
        values = [int(f[0, 0, 0]) for f in frames]
        with self.lock:
            self.calls += 1
            self.batches.append(values)
        self.in_call.set()
        if self.gate is not None:
            assert self.gate.wait(5), "test gate never opened"
        if self.delay:
            time.sleep(self.delay)
        if self.fail_on is not None and self.fail_on in values:
            raise ValueError("boom")
        assert len(frames) <= self.max_batch
        return [[{"bbox": (0, 0, 1, 1), "conf": v / 255, "cls": 0}] for v in values]


def make_engine(detector, **kw):
    kw.setdefault("batch_size", 4)
    kw.setdefault("max_wait_ms", 0)
    return InferenceEngine(lambda: detector, **kw)


@pytest.fixture
def engines():
    made = []

    def _make(detector, **kw):
        e = make_engine(detector, **kw)
        made.append(e)
        return e

    yield _make
    for e in made:
        e.stop(timeout=2)


def hold_scheduler(engine, detector, camera="hold"):
    """Make the scheduler block inside the detector on a sacrificial request; returns its future."""
    fut = engine.submit(camera, frame_of(250))
    assert detector.in_call.wait(2)
    return fut


# ---------------------------------------------------------------------------- routing / batching

def test_concurrent_submits_are_routed_to_the_right_camera(engines):
    det = FakeDetector(max_batch=4, delay=0.002)
    eng = engines(det, batch_size=4, max_wait_ms=5)
    n = 12
    results: dict[int, InferenceResult] = {}
    barrier = threading.Barrier(n)

    def cam(i):
        barrier.wait()
        results[i] = eng.submit(f"cam-{i}", frame_of(i + 1), ts=1000.0 + i).result(5)

    threads = [threading.Thread(target=cam, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)

    assert sorted(results) == list(range(n))
    for i, r in results.items():
        assert r.camera_id == f"cam-{i}"
        assert r.ts == 1000.0 + i
        assert r.detections[0]["conf"] == pytest.approx((i + 1) / 255)
        assert 1 <= r.batch_size <= 4
    assert max(len(b) for b in det.batches) > 1  # some requests actually shared a batch


def test_batch_never_exceeds_batch_size(engines):
    gate = threading.Event()
    det = FakeDetector(max_batch=16, gate=gate)
    eng = engines(det, batch_size=3, max_wait_ms=0)
    hold = hold_scheduler(eng, det)
    futs = [eng.submit(f"cam-{i}", frame_of(i + 1)) for i in range(10)]
    gate.set()
    for f in futs + [hold]:
        f.result(5)
    assert det.batches[0] == [250]
    assert [len(b) for b in det.batches[1:]] == [3, 3, 3, 1]
    assert sum(det.batches[1:], []) == list(range(1, 11))  # FIFO order


def test_fixed_batch_model_runs_round_robin(engines):
    gate = threading.Event()
    det = FakeDetector(max_batch=1, gate=gate)  # like best.onnx (batch dim fixed at 1)
    eng = engines(det, batch_size=4, max_wait_ms=50)
    assert eng.effective_batch == 1
    hold = hold_scheduler(eng, det)
    futs = [eng.submit(f"cam-{i}", frame_of(i + 1)) for i in range(4)]
    gate.set()
    assert [f.result(5).batch_size for f in futs] == [1, 1, 1, 1]
    hold.result(5)
    assert det.batches == [[250], [1], [2], [3], [4]]


def test_latest_only_replaces_the_unserved_request(engines):
    gate = threading.Event()
    det = FakeDetector(gate=gate)
    eng = engines(det, batch_size=4)
    hold = hold_scheduler(eng, det)
    old = eng.submit("cam-a", frame_of(1), ts=1.0)
    new = eng.submit("cam-a", frame_of(2), ts=2.0)
    assert old.cancelled()
    assert eng.pending_count() == 1
    gate.set()
    r = new.result(5)
    assert r.ts == 2.0 and r.detections[0]["conf"] == pytest.approx(2 / 255)
    hold.result(5)
    assert [1] not in det.batches and [2] in det.batches
    with pytest.raises(CancelledError):
        old.result(0)


def test_replacement_keeps_its_place_in_line(engines):
    gate = threading.Event()
    det = FakeDetector(max_batch=1, gate=gate)
    eng = engines(det, batch_size=1)
    hold = hold_scheduler(eng, det)
    eng.submit("a", frame_of(1))
    eng.submit("b", frame_of(2))
    eng.submit("c", frame_of(3))
    last_a = eng.submit("a", frame_of(4))  # a keeps the head of the line, with its newest frame
    gate.set()
    last_a.result(5)
    hold.result(5)
    deadline = time.monotonic() + 5
    while eng.pending_count() and time.monotonic() < deadline:
        time.sleep(0.01)
    time.sleep(0.05)
    assert det.batches == [[250], [4], [2], [3]]


def test_max_wait_is_honoured(engines):
    det = FakeDetector(max_batch=8)
    eng = engines(det, batch_size=4, max_wait_ms=150)
    eng.warmup()
    t0 = time.monotonic()
    r = eng.submit("cam-a", frame_of(1)).result(5)
    waited = time.monotonic() - t0
    assert r.batch_size == 1
    assert 0.13 <= waited < 1.5          # waited for company, but not much longer than max_wait
    assert r.wait_seconds >= 0.13


def test_full_batch_does_not_wait_for_max_wait(engines):
    det = FakeDetector(max_batch=8)
    eng = engines(det, batch_size=4, max_wait_ms=5000)
    eng.warmup()
    t0 = time.monotonic()
    futs = [eng.submit(f"cam-{i}", frame_of(i + 1)) for i in range(4)]
    assert [f.result(3).batch_size for f in futs] == [4, 4, 4, 4]
    assert time.monotonic() - t0 < 2.0


def test_no_camera_starves(engines):
    det = FakeDetector(max_batch=2, delay=0.004)
    eng = engines(det, batch_size=2, max_wait_ms=1)
    eng.warmup()
    served = Counter()
    stop = time.monotonic() + 1.0

    def cam(i):
        while time.monotonic() < stop:
            eng.submit(f"cam-{i}", frame_of(i + 1)).result(5)
            served[i] += 1

    threads = [threading.Thread(target=cam, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    counts = [served[i] for i in range(6)]
    assert min(counts) >= 10, counts
    assert max(counts) <= 1.5 * min(counts) + 2, counts


# ---------------------------------------------------------------------------- errors / lifecycle

def test_detector_error_reaches_every_future_of_the_batch(engines):
    gate = threading.Event()
    det = FakeDetector(max_batch=4, gate=gate, fail_on=2)
    eng = engines(det, batch_size=4)
    hold = hold_scheduler(eng, det)
    futs = [eng.submit(f"cam-{i}", frame_of(i + 1)) for i in range(3)]  # values 1,2,3: one batch
    gate.set()
    hold.result(5)
    for f in futs:
        with pytest.raises(ValueError, match="boom"):
            f.result(5)
    # the engine keeps serving afterwards
    assert eng.submit("cam-x", frame_of(9)).result(5).detections


def test_stop_cancels_pending_and_resolves_running(engines):
    gate = threading.Event()
    det = FakeDetector(max_batch=1, gate=gate)
    eng = engines(det, batch_size=1)
    running = hold_scheduler(eng, det)
    pending = [eng.submit(f"cam-{i}", frame_of(i + 1)) for i in range(3)]
    stopper = threading.Thread(target=eng.stop, kwargs={"timeout": 5})
    stopper.start()
    time.sleep(0.05)
    assert all(f.cancelled() for f in pending)
    gate.set()
    stopper.join(5)
    assert running.result(1).camera_id == "hold"   # the batch in flight still completes
    assert eng._thread is None

    with pytest.raises(EngineClosed):
        eng.submit("cam-a", frame_of(1)).result(1)

    eng.start()  # re-opens (lifespan restart)
    assert eng.submit("cam-a", frame_of(1)).result(5).camera_id == "cam-a"


def test_cancel_drops_one_cameras_request(engines):
    gate = threading.Event()
    det = FakeDetector(gate=gate)
    eng = engines(det, batch_size=4)
    hold = hold_scheduler(eng, det)
    a = eng.submit("cam-a", frame_of(1))
    b = eng.submit("cam-b", frame_of(2))
    assert eng.cancel("cam-a") is True
    assert eng.cancel("cam-a") is False
    gate.set()
    assert a.cancelled()
    assert b.result(5).camera_id == "cam-b"
    hold.result(5)


def test_model_loads_once_under_concurrency():
    loads = []

    def factory():
        loads.append(1)
        time.sleep(0.05)
        return FakeDetector()

    eng = InferenceEngine(factory, batch_size=4, max_wait_ms=0)
    try:
        threads = [threading.Thread(target=eng.warmup) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(5)
        futs = [eng.submit(f"cam-{i}", frame_of(i)) for i in range(4)]
        for f in futs:
            f.result(5)
        assert len(loads) == 1 and eng.load_count == 1
    finally:
        eng.stop()


def test_load_failure_fails_the_waiting_requests():
    def factory():
        raise RuntimeError("no weights")

    eng = InferenceEngine(factory, batch_size=2, max_wait_ms=0)
    try:
        with pytest.raises(RuntimeError, match="no weights"):
            eng.submit("cam-a", frame_of(1)).result(5)
    finally:
        eng.stop()


def test_unknown_backend_is_rejected():
    with pytest.raises(ValueError, match="unknown detector backend"):
        create_detector("tensorrt-magic", "x.onnx")


def test_engine_construction_loads_nothing():
    calls = []
    eng = InferenceEngine(lambda: calls.append(1) or FakeDetector())
    assert not eng.loaded and calls == []
    eng.stop()


# ---------------------------------------------------------------------------- recorders share one engine

CAMS = [f"00000000-0000-4000-8000-00000000000{i}" for i in range(1, 5)]


@pytest.fixture
def recorder_env(tmp_path, monkeypatch):
    from app.services import streamming_service as ss

    class DummyTracker:
        def __init__(self, *a, **k):
            self.updates = []

        def update(self, detections):
            self.updates.append(detections)
            return []

        def reset(self):
            pass

    monkeypatch.setattr(ss, "ByteTrackTracker", DummyTracker)
    monkeypatch.setattr(ss, "RECORDINGS_PATH", str(tmp_path))
    monkeypatch.setattr(ss.CameraRepository, "get_user_id", staticmethod(lambda cid: "user"))
    monkeypatch.setattr(ss.CameraRepository, "get_state_of_camera", staticmethod(lambda cid: None))
    from app.services import notification_accounts

    monkeypatch.setattr(notification_accounts.account_cache, "get", lambda uid: [])
    return ss


def test_four_recorders_share_one_detector_load(recorder_env):
    ss = recorder_env
    loads = []
    det = FakeDetector(max_batch=4)

    def factory():
        loads.append(1)
        return det

    eng = InferenceEngine(factory, batch_size=4, max_wait_ms=2)
    recorders = []
    try:
        threads = [threading.Thread(target=lambda c=c: recorders.append(ss.StreamRecorder(c, inference_engine=eng)))
                   for c in CAMS]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
        assert len(recorders) == 4 and len(loads) == 1
        assert not any(hasattr(r, "model") for r in recorders)  # no per-camera detector any more

        # _detect goes through the shared engine and returns this camera's detections
        for i, r in enumerate(sorted(recorders, key=lambda r: r.camera_id)):
            dets = r._detect(frame_of(i + 10))
            assert dets[0]["conf"] == pytest.approx((i + 10) / 255)
    finally:
        for r in recorders:
            r.stop(timeout=2)
        eng.stop()


def test_recorder_detect_returns_none_when_engine_cannot_answer(recorder_env):
    ss = recorder_env
    eng = InferenceEngine(lambda: FakeDetector(), batch_size=1, max_wait_ms=0)
    r = ss.StreamRecorder(CAMS[0], inference_engine=eng)
    try:
        eng.stop()
        assert r._detect(frame_of(1)) is None      # EngineClosed: logged, frame treated as non-detection
    finally:
        r.stop(timeout=2)


def test_recorder_stop_cancels_its_pending_request(recorder_env):
    ss = recorder_env
    gate = threading.Event()
    det = FakeDetector(max_batch=1, gate=gate)
    eng = InferenceEngine(lambda: det, batch_size=1, max_wait_ms=0)
    r = ss.StreamRecorder(CAMS[0], inference_engine=eng)
    try:
        hold = hold_scheduler(eng, det)
        out = {}
        t = threading.Thread(target=lambda: out.setdefault("dets", r._detect(frame_of(3))))
        t.start()
        deadline = time.monotonic() + 2
        while eng.pending_count() == 0 and time.monotonic() < deadline:
            time.sleep(0.005)
        r.request_stop()       # evicted / shutting down: the worker must not wait for the scheduler
        t.join(2)
        assert not t.is_alive() and out["dets"] is None
        assert eng.pending_count() == 0
        gate.set()
        hold.result(5)
    finally:
        gate.set()
        r.stop(timeout=2)
        eng.stop()
