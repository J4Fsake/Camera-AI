"""Per-camera mp4 recorder (P1-6): raw frames → H.264 (PyAV/libx264) in fragmented MP4 segments.

* **Real time.** Each frame's PTS is its receive timestamp (``time.time()`` when the websocket
  delivered it) relative to the segment's first frame, in a 1/90000 time base. The video therefore
  has a variable frame rate and plays back at the speed things happened, whatever fps the pipeline
  reached (BUG-1). Each packet's duration is the gap to the next frame, so a segment ends exactly
  where the next one starts.
* **Crash-safe.** fMP4 (``frag_keyframe+empty_moov+default_base_moof``): the header is written up
  front, a fragment is cut at every keyframe (``gop_frames``) and at least every second
  (``frag_duration``), and the file is flushed after each one, so after a kill -9 the file still
  plays up to the last complete fragment (≈ the last second).
* **Wall-clock segments.** A segment ends on the next multiple of ``segment_seconds`` of local time
  (60 → on the minute) and at local midnight (files live in per-day folders). Also on a resolution
  change, a backwards clock jump, ``finalize()`` (camera IDLE) and ``close()`` (recorder stops).
* **Off the pipeline thread.** ``write()`` copies the frame into a bounded queue and returns; one
  encoder thread per camera does the rest. Queue full → the frame is dropped and counted
  (``camera_frames_dropped_total{stage="record_queue"}``), the pipeline never waits.
* **Metadata.** ``meta.json`` in the day folder (entry added at open, completed at close) and the
  ``recordings`` table (insert at open, update at close) through ``RecordingStore``.

Only the encoder thread touches PyAV objects, ``meta.json`` and the segment state, so each container
is closed exactly once. Phase 2 (MediaMTX records the camera's own H.264) turns this off with
``RECORDING_ENABLED=false``.
"""

import logging
import os
import threading
import uuid
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from fractions import Fraction
from typing import Optional

import av

from app.core.metrics import FRAMES_DROPPED, stage_timer
from app.services.recording_catalog import RecordingStore, read_meta, upsert_meta_entry

logger = logging.getLogger(__name__)

TIME_BASE_HZ = 90000
TIME_BASE = Fraction(1, TIME_BASE_HZ)
CODEC = "h264"
MOVFLAGS = "frag_keyframe+empty_moov+default_base_moof"
MUXER_OPTIONS = {
    "movflags": MOVFLAGS,
    "frag_duration": "1000000",   # µs: also cut a fragment every second (low fps → long GOPs)
    "flush_packets": "1",         # write each finished fragment to the OS right away
}

_FRAME, _FINALIZE, _STOP = "frame", "finalize", "stop"

# Duration given to a segment's last frame when no next frame is known (IDLE / stop).
_DEFAULT_FRAME_INTERVAL = 1 / 15
_MAX_FRAME_INTERVAL = 1.0
# Wall clock stepped back by more than this (NTP correction): start a new segment.
_CLOCK_BACK_TOLERANCE = 1.0
# After a failed open (disk full, no encoder), frames are dropped for this long before retrying.
_OPEN_RETRY_SECONDS = 10.0


def segment_end(ts: float, segment_seconds: int) -> float:
    """Epoch time at which the segment containing ``ts`` must end: the next multiple of
    ``segment_seconds`` since local midnight, or the next local midnight if that comes first."""
    local = datetime.fromtimestamp(ts)
    midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
    since_midnight = (local - midnight).total_seconds()
    boundary = midnight + timedelta(seconds=(since_midnight // segment_seconds + 1) * segment_seconds)
    return min(boundary, midnight + timedelta(days=1)).timestamp()


def _local(ts: float) -> datetime:
    return datetime.fromtimestamp(ts).astimezone()


def _utc_iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat()


@dataclass
class _Segment:
    container: object
    stream: object
    path: str
    day_dir: str
    rel_path: str               # "<YYYY-MM-DD>/record_HHMMSS.mp4"
    recording_id: str
    meta: dict
    origin: float               # epoch ts of the first frame (PTS 0)
    end_ts: float               # wall-clock rotation point
    day: str
    size: tuple
    last_pts: int = -1
    frames: int = 0
    interval: float = _DEFAULT_FRAME_INTERVAL
    pending: Optional[object] = field(default=None, repr=False)


class SegmentWriter:
    def __init__(
        self,
        camera_id: str,
        user_id: Optional[str],
        camera_dir: str,
        *,
        segment_seconds: int = 60,
        queue_frames: int = 60,
        crf: int = 23,
        gop_frames: int = 30,
        store: Optional[RecordingStore] = None,
    ):
        self.camera_id = camera_id
        self.user_id = user_id
        self.camera_dir = str(camera_dir)
        self.segment_seconds = int(segment_seconds)
        self.queue_frames = max(1, int(queue_frames))
        self.crf = int(crf)
        self.gop_frames = max(1, int(gop_frames))
        self.store = store if store is not None else RecordingStore()

        self._cond = threading.Condition()
        self._items: deque = deque()
        self._queued_frames = 0
        self._thread: Optional[threading.Thread] = None
        self._closed = False

        # Encoder-thread state
        self._seg: Optional[_Segment] = None
        self._open_retry_at = 0.0

        # Stats (read from any thread)
        self.dropped_frames = 0
        self.segments_closed = 0
        self.current_file: Optional[str] = None     # rel path of the open segment

    # ------------------------------------------------------------------ producer side (any thread)
    @property
    def is_open(self) -> bool:
        return self.current_file is not None

    def write(self, frame, ts: float) -> bool:
        """Queue a raw BGR frame received at epoch ``ts``. Never blocks; False if it was dropped."""
        with self._cond:
            if self._closed:
                return False
            if self._queued_frames >= self.queue_frames:
                self.dropped_frames += 1
                FRAMES_DROPPED.labels(self.camera_id, "record_queue").inc()
                return False
            self._ensure_thread()
            # The pipeline draws boxes on its frame right after this: keep our own copy.
            self._items.append((_FRAME, frame.copy(), float(ts)))
            self._queued_frames += 1
            self._cond.notify()
        return True

    def finalize(self) -> None:
        """Close the open segment after the frames already queued (camera went IDLE)."""
        with self._cond:
            if self._closed or self._thread is None:
                return
            self._items.append((_FINALIZE, None, None))
            self._cond.notify()

    def close(self, timeout: float = 3.0) -> bool:
        """Encode what is queued, close the segment and stop the thread. True if it exited in time."""
        with self._cond:
            if not self._closed:
                self._closed = True
                if self._thread is not None:
                    self._items.append((_STOP, None, None))
                    self._cond.notify()
            thread = self._thread
        if thread is None or thread is threading.current_thread():
            return True
        thread.join(timeout)
        if thread.is_alive():
            logger.warning("Camera %s: recording thread still busy after %.1f s", self.camera_id, timeout)
            return False
        return True

    def _ensure_thread(self) -> None:   # under self._cond
        if self._thread is None:
            self._thread = threading.Thread(
                target=self._run, name=f"segment-{self.camera_id[:8]}", daemon=True)
            self._thread.start()

    # ------------------------------------------------------------------ encoder thread
    def _run(self) -> None:
        while True:
            with self._cond:
                while not self._items:
                    self._cond.wait()
                kind, frame, ts = self._items.popleft()
                if kind == _FRAME:
                    self._queued_frames -= 1
            try:
                if kind == _FRAME:
                    self._encode(frame, ts)
                else:
                    self._close_segment()
            except Exception:
                logger.exception("Camera %s: recording failed; dropping the open segment", self.camera_id)
                self._abandon_segment()
            if kind == _STOP:
                return

    def _encode(self, frame, ts: float) -> None:
        h, w = frame.shape[:2]
        seg = self._seg
        if seg is not None:
            seg_last_ts = seg.origin + max(seg.last_pts, 0) / TIME_BASE_HZ
            if ts >= seg.end_ts or _local(ts).strftime("%Y-%m-%d") != seg.day:
                self._close_segment(next_ts=ts)
            elif ts < seg_last_ts - _CLOCK_BACK_TOLERANCE:
                logger.warning("Camera %s: wall clock went back %.1f s, starting a new segment",
                               self.camera_id, seg_last_ts - ts)
                self._close_segment()
            elif (w, h) != seg.size:
                self._close_segment(next_ts=ts)
        if self._seg is None:
            if ts < self._open_retry_at:
                self.dropped_frames += 1
                FRAMES_DROPPED.labels(self.camera_id, "record_error").inc()
                return
            try:
                self._seg = self._open(ts, w, h)
            except Exception:
                logger.exception("Camera %s: cannot open a recording segment; retrying in %.0f s",
                                 self.camera_id, _OPEN_RETRY_SECONDS)
                self._open_retry_at = ts + _OPEN_RETRY_SECONDS
                return
        seg = self._seg

        pts = int(round((ts - seg.origin) * TIME_BASE_HZ))
        if pts <= seg.last_pts:            # same timestamp / small clock step back: stay monotonic
            pts = seg.last_pts + 1
        if seg.last_pts >= 0:
            gap = (pts - seg.last_pts) / TIME_BASE_HZ
            if gap <= _MAX_FRAME_INTERVAL:
                seg.interval = gap
        with stage_timer("record_encode"):
            vf = av.VideoFrame.from_ndarray(frame, format="bgr24")
            vf.pts = pts
            vf.time_base = TIME_BASE
            for packet in seg.stream.encode(vf):
                self._mux(seg, packet)
        seg.last_pts = pts
        seg.frames += 1

    @staticmethod
    def _mux(seg: _Segment, packet) -> None:
        """Hold one packet back so its duration can be set to the gap until the next one."""
        if seg.pending is not None:
            seg.pending.duration = max(1, packet.pts - seg.pending.pts)
            seg.container.mux(seg.pending)
        seg.pending = packet

    def _free_name(self, day_dir: str, start: datetime) -> str:
        # A reconnect within the same second must not overwrite the previous file: next free second
        # (names stay record_HHMMSS.mp4, what /play_video accepts).
        taken = {item.get("file") for item in read_meta(day_dir)}
        candidate = start
        for _ in range(60):
            name = f"record_{candidate.strftime('%H%M%S')}.mp4"
            if name not in taken and not os.path.exists(os.path.join(day_dir, name)):
                return name
            nxt = candidate + timedelta(seconds=1)
            if nxt.date() != start.date():
                break
            candidate = nxt
        raise RuntimeError(f"no free segment file name near {start:%H:%M:%S} in {day_dir}")

    def _open(self, ts: float, w: int, h: int) -> _Segment:
        start = _local(ts)
        day = start.strftime("%Y-%m-%d")
        day_dir = os.path.join(self.camera_dir, day)
        os.makedirs(day_dir, exist_ok=True)
        filename = self._free_name(day_dir, start)
        path = os.path.join(day_dir, filename)

        container = av.open(path, mode="w", format="mp4", options=dict(MUXER_OPTIONS))
        try:
            stream = container.add_stream("libx264")
            # yuv420p needs even dimensions; PyAV rescales each frame to the stream size.
            stream.width, stream.height = max(2, w - w % 2), max(2, h - h % 2)
            stream.pix_fmt = "yuv420p"
            stream.time_base = TIME_BASE
            stream.codec_context.time_base = TIME_BASE
            stream.options = {
                "preset": "veryfast", "tune": "zerolatency",
                "crf": str(self.crf), "g": str(self.gop_frames),
            }
        except Exception:
            container.close()
            raise

        rel_path = f"{day}/{filename}"
        meta = {
            "file": filename,
            "start": start.strftime("%H:%M:%S"),
            "end": None,
            "started_at": start.isoformat(),
            "ended_at": None,
            "duration_ms": None,
            "size_bytes": None,
            "codec": CODEC,
        }
        seg = _Segment(
            container=container, stream=stream, path=path, day_dir=day_dir, rel_path=rel_path,
            recording_id=str(uuid.uuid4()), meta=meta, origin=ts,
            end_ts=segment_end(ts, self.segment_seconds), day=day, size=(w, h),
        )
        try:
            upsert_meta_entry(day_dir, meta)
        except Exception:
            logger.exception("Camera %s: writing meta.json failed", self.camera_id)
        self.store.opened({
            "id": seg.recording_id,
            "camera_id": self.camera_id,
            "user_id": self.user_id,
            "started_at": _utc_iso(ts),
            "path": rel_path,
            "codec": CODEC,
        })
        self.current_file = rel_path
        logger.info("Camera %s: recording started: %s", self.camera_id, rel_path)
        return seg

    def _close_segment(self, next_ts: Optional[float] = None) -> None:
        seg = self._seg
        if seg is None:
            return
        self._seg = None
        self.current_file = None

        last_ts = seg.origin + max(seg.last_pts, 0) / TIME_BASE_HZ
        tail = seg.interval
        if next_ts is not None and 0 < next_ts - last_ts <= _MAX_FRAME_INTERVAL:
            tail = next_ts - last_ts
        try:
            for packet in seg.stream.encode(None):   # flush the encoder
                self._mux(seg, packet)
            if seg.pending is not None:
                seg.pending.duration = max(1, int(round(tail * TIME_BASE_HZ)))
                seg.container.mux(seg.pending)
                seg.pending = None
        finally:
            seg.container.close()

        duration = (max(seg.last_pts, 0) / TIME_BASE_HZ + tail) if seg.frames else 0.0
        ended = seg.origin + duration
        try:
            size = os.path.getsize(seg.path)
        except OSError:
            size = None
        seg.meta.update({
            "end": _local(ended).strftime("%H:%M:%S"),
            "ended_at": _local(ended).isoformat(),
            "duration_ms": int(round(duration * 1000)),
            "size_bytes": size,
        })
        try:
            upsert_meta_entry(seg.day_dir, seg.meta)
        except Exception:
            logger.exception("Camera %s: updating meta.json failed", self.camera_id)
        self.store.closed(seg.recording_id, {
            "ended_at": _utc_iso(ended),
            "duration_ms": seg.meta["duration_ms"],
            "size_bytes": size,
        })
        self.segments_closed += 1
        logger.info("Camera %s: segment finalized: %s (%d frames, %.1f s)",
                    self.camera_id, seg.rel_path, seg.frames, duration)

    def _abandon_segment(self) -> None:
        """After an encode error: close the container best-effort; the entry stays open (hidden)."""
        seg, self._seg = self._seg, None
        self.current_file = None
        if seg is None:
            return
        try:
            seg.container.close()
        except Exception:
            pass

