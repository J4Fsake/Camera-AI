"""P1-6: SegmentWriter (PyAV, real timestamps, wall-clock rotation, fMP4) and the recordings catalog."""

import json
import logging
import random
import shutil
from datetime import datetime

import av
import numpy as np
import pytest

from app.core.metrics import FRAMES_DROPPED
from app.services import recording_catalog
from app.services.recording_catalog import RecordingStore, day_segments
from app.services.segment_writer import SegmentWriter, segment_end

CAM = "11111111-1111-4111-8111-111111111111"
USER = "22222222-2222-4222-8222-222222222222"


class FakeRepo:
    def __init__(self, fail=False):
        self.fail = fail
        self.rows = {}
        self.calls = 0

    def _maybe_fail(self):
        self.calls += 1
        if self.fail:
            raise RuntimeError("relation public.recordings does not exist")

    def insert(self, row):
        self._maybe_fail()
        self.rows[row["id"]] = dict(row)

    def update(self, recording_id, fields):
        self._maybe_fail()
        self.rows[recording_id].update(fields)

    def list_day(self, camera_id, day):
        self._maybe_fail()
        return [r for r in self.rows.values() if r["camera_id"] == camera_id and r["path"].startswith(day + "/")]

    def delete_day(self, camera_id, day):
        self._maybe_fail()


@pytest.fixture(autouse=True)
def _fresh_failure_log(monkeypatch):
    monkeypatch.setattr(recording_catalog, "db_failures", recording_catalog._FailureLog())


def _ts(*args) -> float:
    return datetime(*args).timestamp()   # server-local wall clock


def _writer(tmp_path, repo=None, **kw):
    store = RecordingStore(repo or FakeRepo(), submit=lambda fn: fn())
    kw.setdefault("queue_frames", 1000)   # tests push faster than real time
    return SegmentWriter(CAM, USER, str(tmp_path), store=store, **kw)


def _frame(i: int, w=160, h=120):
    f = np.zeros((h, w, 3), np.uint8)
    f[:, : (i * 7) % w] = 200   # moving edge: every frame differs
    return f


def _run(writer, stamps, **frame_kw):
    for i, ts in enumerate(stamps):
        assert writer.write(_frame(i, **frame_kw), ts)
    assert writer.close(timeout=20)


def _probe(path):
    """(frame pts in seconds, container duration in seconds) read back with PyAV."""
    with av.open(str(path)) as c:
        s = c.streams.video[0]
        times = [float(f.pts * f.time_base) for f in c.decode(s)]
        duration = c.duration / av.time_base if c.duration else None
    return times, duration


def _meta(day_dir):
    return json.loads((day_dir / "meta.json").read_text(encoding="utf-8"))


# ====================================================================== timestamps

def test_segment_end_aligned_to_local_clock_and_midnight():
    assert segment_end(_ts(2026, 12, 23, 12, 0, 50), 60) == _ts(2026, 12, 23, 12, 1, 0)
    assert segment_end(_ts(2026, 12, 23, 12, 1, 0), 60) == _ts(2026, 12, 23, 12, 2, 0)
    assert segment_end(_ts(2026, 12, 23, 12, 7, 0), 300) == _ts(2026, 12, 23, 12, 10, 0)
    assert segment_end(_ts(2026, 12, 23, 23, 59, 30), 3600) == _ts(2026, 12, 24, 0, 0, 0)


def test_variable_fps_keeps_real_time(tmp_path):
    rnd = random.Random(7)
    t0 = _ts(2026, 12, 23, 10, 0, 5)
    stamps, t = [], t0
    while t < t0 + 40:                     # 2..30 fps, jittery, all inside one minute
        stamps.append(t)
        t += rnd.choice([1 / 30, 1 / 15, 1 / 15, 0.1, 0.2, 0.5])
    repo = FakeRepo()
    _run(_writer(tmp_path, repo), stamps)

    files = list(tmp_path.rglob("*.mp4"))
    assert len(files) == 1
    times, duration = _probe(files[0])
    assert len(times) == len(stamps)
    # every frame sits at its receive time (1/90000 rounding)
    assert max(abs(got - (exp - t0)) for got, exp in zip(times, stamps)) < 0.001
    wall = stamps[-1] - t0
    last_gap = stamps[-1] - stamps[-2]
    assert duration == pytest.approx(wall + last_gap, abs=1 / 15)     # within one frame
    meta = _meta(files[0].parent)[0]
    assert meta["duration_ms"] == pytest.approx((wall + last_gap) * 1000, abs=2)
    (row,) = repo.rows.values()
    assert row["path"] == f"{files[0].parent.name}/{files[0].name}"
    assert row["user_id"] == USER and row["codec"] == "h264" and row["size_bytes"] == files[0].stat().st_size
    started = datetime.fromisoformat(row["started_at"])
    assert started.utcoffset().total_seconds() == 0 and started.timestamp() == pytest.approx(t0, abs=1e-3)


def test_rotation_on_wall_clock_and_total_duration(tmp_path):
    t0 = _ts(2026, 12, 23, 12, 0, 50)
    stamps = [t0 + i * 0.1 for i in range(800)]           # 12:00:50 → 12:02:09.9 at 10 fps
    w = _writer(tmp_path)
    _run(w, stamps)
    day_dir = tmp_path / "2026-12-23"
    meta = _meta(day_dir)
    assert [m["file"] for m in meta] == ["record_120050.mp4", "record_120100.mp4", "record_120200.mp4"]
    durations = [_probe(day_dir / m["file"])[1] for m in meta]
    assert durations[0] == pytest.approx(10, abs=0.1)
    assert durations[1] == pytest.approx(60, abs=0.1)
    # segments are back to back: the sum is the wall-clock span (+ the last frame's own interval)
    assert sum(durations) == pytest.approx(stamps[-1] - t0 + 0.1, abs=0.1)
    assert meta[1]["started_at"] == meta[0]["ended_at"] and meta[2]["started_at"] == meta[1]["ended_at"]
    assert w.segments_closed == 3


def test_rotation_at_midnight_goes_to_the_new_day_folder(tmp_path):
    t0 = _ts(2026, 12, 23, 23, 59, 55)
    stamps = [t0 + i * 0.25 for i in range(40)]           # → 00:00:04.75
    _run(_writer(tmp_path, segment_seconds=3600), stamps)
    first = _meta(tmp_path / "2026-12-23")
    second = _meta(tmp_path / "2026-12-24")
    assert [m["file"] for m in first] == ["record_235955.mp4"]
    assert [m["file"] for m in second] == ["record_000000.mp4"]
    assert first[0]["end"] == "00:00:00" and first[0]["duration_ms"] == 5000


def test_resolution_change_and_finalize_start_new_segments(tmp_path):
    t0 = _ts(2026, 12, 23, 9, 30, 0)
    w = _writer(tmp_path)
    for i in range(10):
        w.write(_frame(i), t0 + i * 0.1)
    for i in range(10, 20):
        w.write(_frame(i, w=321, h=241), t0 + i * 0.1)    # odd size: encoded at 320x240
    w.finalize()
    for i in range(20, 25):
        w.write(_frame(i), t0 + 5 + i * 0.1)
    assert w.close(timeout=20)
    meta = _meta(tmp_path / "2026-12-23")
    assert len(meta) == 3 and all(m["ended_at"] for m in meta)
    with av.open(str(tmp_path / "2026-12-23" / meta[1]["file"])) as c:
        s = c.streams.video[0]
        assert (s.codec_context.width, s.codec_context.height) == (320, 240)


def test_open_segment_is_playable_without_close(tmp_path):
    """kill -9 stand-in: the file is read while the writer still has it open (never closed)."""
    t0 = _ts(2026, 12, 23, 8, 0, 0)
    w = _writer(tmp_path)                 # GOP 30 frames = 6 s at 5 fps
    for i in range(45):
        w.write(_frame(i), t0 + i / 5)
    # wait until the encoder thread has consumed the queue
    import time
    deadline = time.monotonic() + 10
    while w._queued_frames and time.monotonic() < deadline:
        time.sleep(0.01)
    time.sleep(0.2)
    src = next(tmp_path.rglob("*.mp4"))
    copy = tmp_path / "crash_copy.mp4"
    shutil.copyfile(src, copy)
    times, _ = _probe(copy)
    # fragments are cut every second too (frag_duration), not only per 6 s GOP: ≤ ~1 s is lost
    assert len(times) >= 38 and times[-1] >= 7.4
    assert _meta(src.parent)[0]["end"] is None          # still open: hidden by the API
    w.close(timeout=20)


# ====================================================================== queue / failures

def test_queue_full_drops_and_counts(tmp_path, monkeypatch):
    w = _writer(tmp_path, queue_frames=3)
    monkeypatch.setattr(w, "_ensure_thread", lambda: None)   # encoder never runs
    before = FRAMES_DROPPED.labels(CAM, "record_queue")._value.get()
    t0 = _ts(2026, 12, 23, 7, 0, 0)
    results = [w.write(_frame(i), t0 + i) for i in range(8)]
    assert results == [True] * 3 + [False] * 5
    assert w.dropped_frames == 5
    assert FRAMES_DROPPED.labels(CAM, "record_queue")._value.get() - before == 5
    assert w.close(timeout=1)          # no thread: nothing to join


def test_db_failure_is_logged_once_and_meta_json_still_written(tmp_path, caplog):
    repo = FakeRepo(fail=True)
    t0 = _ts(2026, 12, 23, 12, 0, 30)
    stamps = [t0 + i * 0.5 for i in range(300)]          # 12:00:30 → 12:02:59.5: 3 segments
    with caplog.at_level(logging.WARNING, logger="app.services.recording_catalog"):
        _run(_writer(tmp_path, repo), stamps)
    warnings = [r for r in caplog.records if r.name == "app.services.recording_catalog"]
    assert len(warnings) == 2         # insert once, update once (not per segment / frame)
    assert repo.calls == 6
    day_dir = tmp_path / "2026-12-23"
    meta = _meta(day_dir)
    assert len(meta) == 3 and all(m["ended_at"] for m in meta)

    # API side: DB down → the day is listed from meta.json
    segs = day_segments(CAM, "2026-12-23", day_dir, repo=repo)
    assert [s["file"] for s in segs] == [m["file"] for m in meta]
    assert all(s["started_at"] and s["ended_at"] and s["duration_ms"] > 0 for s in segs)


def test_failure_log_reports_again_after_recovery(caplog):
    log = recording_catalog._FailureLog()
    with caplog.at_level(logging.INFO, logger="app.services.recording_catalog"):
        log.failed("insert", RuntimeError("x"))
        log.failed("insert", RuntimeError("x"))
        log.ok("insert")
        log.failed("insert", RuntimeError("x"))
    msgs = [r.getMessage() for r in caplog.records]
    assert sum("failed" in m for m in msgs) == 2 and sum("works again" in m for m in msgs) == 1


# ====================================================================== catalog (API side)

def test_day_segments_merges_db_and_legacy_meta(tmp_path):
    day = "2026-12-23"
    day_dir = tmp_path / day
    day_dir.mkdir()
    for name in ("record_080000.mp4", "record_090000.mp4", "record_100000.mp4", "record_110000.mp4"):
        (day_dir / name).write_bytes(b"x")
    (day_dir / "meta.json").write_text(json.dumps([
        {"start": "08:00:00", "end": "08:01:00", "file": "record_080000.mp4"},          # pre-P1-6
        {"start": "09:00:00", "end": None, "file": "record_090000.mp4"},                # open/crashed
        {"start": "10:00:00", "end": "10:00:30", "file": "record_100000.mp4"},          # DB has better data
        {"start": "12:00:00", "end": "12:01:00", "file": "record_120000.mp4"},          # file deleted
    ]), encoding="utf-8")
    repo = FakeRepo()
    t10 = _ts(2026, 12, 23, 10, 0, 0)
    repo.rows["a"] = {"id": "a", "camera_id": CAM, "path": f"{day}/record_100000.mp4",
                      "started_at": datetime.fromtimestamp(t10).astimezone().isoformat(),
                      "ended_at": datetime.fromtimestamp(t10 + 59.5).astimezone().isoformat(),
                      "duration_ms": 59500, "size_bytes": 1, "codec": "h264"}
    repo.rows["b"] = {"id": "b", "camera_id": CAM, "path": f"{day}/record_110000.mp4",   # no meta entry
                      "started_at": datetime.fromtimestamp(t10 + 3600).astimezone().isoformat(),
                      "ended_at": None, "duration_ms": None, "size_bytes": None, "codec": "h264"}
    segs = day_segments(CAM, day, day_dir, repo=repo)
    assert [s["file"] for s in segs] == ["record_080000.mp4", "record_100000.mp4"]
    legacy, from_db = segs
    assert legacy["duration_ms"] == 60000 and legacy["start"] == "08:00:00"
    assert datetime.fromisoformat(legacy["started_at"]).timestamp() == _ts(2026, 12, 23, 8, 0, 0)
    assert from_db["duration_ms"] == 59500 and from_db["end"] == "10:00:59"

    assert day_segments(CAM, "2026-12-22", tmp_path / "2026-12-22", repo=FakeRepo()) is None


def test_legacy_segment_past_midnight():
    seg = recording_catalog._normalize({"start": "23:59:30", "end": "00:00:30", "file": "f.mp4"}, "2026-12-23")
    assert seg["duration_ms"] == 60000
