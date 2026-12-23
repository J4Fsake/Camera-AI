"""``CameraPipeline``: one camera's AI loop, independent of any web framework and of where frames come
from / go to.

    FrameSource.read() ─▶ [_on_frame hook: recording] ─▶ process():
        detect (shared InferenceEngine, every ``frame_skip``-th frame) → ByteTrack → zones →
        IntrusionManager → EventDeduper → EventSink (non-blocking) → FaceWorker (async) → FrameResult
    ─▶ every ResultSink.publish(FrameResult)

Used by ``StreamRecorder`` (API, legacy_ws: websocket queue → MJPEG) and by the AI worker
(``app.worker``: RTSP → Redis Streams). State changed from other threads (feature flags, zones,
gallery) is guarded by ``state_lock`` / ``_face_lock`` and applied on the next frame; the control
methods (``set_zones``, ``set_gallery``, ``set_person_detection``, ``set_face_recognition``) are
thread-safe and cheap, so they can be called from a request handler or a Redis subscriber thread.
"""

import logging
import threading
import time
from concurrent.futures import CancelledError, TimeoutError as FutureTimeout
from typing import Callable, Iterable, Optional

from app.ai.inference_engine import get_inference_engine
from app.ai.recognizers.face_gallery import FaceGallery
from app.ai.trackers.bytetrack_tracker import ByteTrackTracker
from app.core.config import settings
from app.core.metrics import EVENT_QUEUE_DEPTH, FRAMES_PROCESSED, MJPEG_VIEWERS, PIPELINE_FPS, stage_timer
from app.pipeline.sources import FrameSource
from app.pipeline.types import FrameResult, TrackResult
from app.services.event_sink import EventDeduper, EventSink, IntrusionEvent, publish_event, utc_from_timestamp
from app.services.face_worker import UNKNOWN, FaceJob, IdentityPolicy, TrackIdentity, get_face_worker
from app.services.intrusion_service import IntrusionManager
from app.services.restricted_zone_service import RestrictedZoneService

logger = logging.getLogger(__name__)

FR_OFF_LABEL = "FR-OFF"


class CameraPipeline:
    """Per-camera processing loop on its own thread (``start`` / ``request_stop`` / ``join``).

    Frame skip trade-off: YOLO + ByteTrack run on every ``frame_skip``-th frame only. On the frames in
    between the tracker is NOT stepped (feeding it stale detections dragged boxes back to old
    positions, BUG-3); the last tracks are reused as-is, so drawn boxes lag the person by up to
    ``frame_skip - 1`` frames, and intrusion checks / face recognition attempts happen only on
    detection frames, where the boxes match the pixels. ``frame_skip=1`` removes the lag at the cost
    of one inference per frame.
    """

    def __init__(self, camera_id: str, user_id: Optional[str], *,
                 source: FrameSource,
                 sinks: Iterable = (),
                 event_sink: Optional[EventSink] = None,
                 inference_engine=None,
                 face_worker=None,
                 tracker_factory: Optional[Callable] = None,
                 frame_skip: Optional[int] = None,
                 fixed_fps: float = 15,
                 person_detection: bool = False,
                 face_recognition: bool = False,
                 zones: Optional[list] = None,
                 gallery: Optional[FaceGallery] = None,
                 thread_name: Optional[str] = None):
        self.camera_id = camera_id
        self.user_id = user_id
        self.source = source
        self.sinks = list(sinks)

        self.frame_skip = max(1, int(frame_skip or settings.frame_skip))
        self.frame_id = 0
        # Pipeline rate cap when AI is off (and ByteTrack's buffer); recordings use real timestamps.
        self.fixed_fps = fixed_fps

        # Person detection runs in the process-wide InferenceEngine (ai/inference_engine.py): one model
        # and one scheduler thread for every camera. warmup() loads it once (first pipeline; callers
        # create pipelines off the event loop), later pipelines reuse it.
        self.inference = inference_engine or get_inference_engine()
        self.inference.warmup()
        self.inference_timeout = settings.inference_timeout_seconds
        self._detect_error_logged_at = 0.0
        self._sink_error_logged_at = 0.0
        # One tracker per camera, independent of the detector. It is only stepped on detection
        # frames, so keep lost tracks ~2 s whatever fixed_fps / frame_skip are.
        self.tracker = (tracker_factory or ByteTrackTracker)(
            lost_track_buffer=max(1, round(2.0 * fixed_fps / self.frame_skip)),
        )
        self._tracked = []
        self.intrusion_mgr = IntrusionManager(hold_seconds=settings.intrusion_hold_seconds,
                                              anchor=settings.intrusion_anchor)
        # Same (camera, zone, identity) → one event per cooldown, whatever the track ids.
        self.event_deduper = EventDeduper(settings.event_cooldown_seconds)
        self.event_sink = event_sink

        # Restricted zones: raw rows (normalised polygon_points), scaled to the frame size on the
        # pipeline thread whenever they change or the resolution changes.
        self.state_lock = threading.Lock()
        self.restricted_zones = list(zones or [])
        self.polygons = []
        self.zone_update_requested = True
        self._zones_size = None

        # Face recognition (async, see services/face_worker.py). Models live in the process-wide
        # FaceEngine used by the shared FaceWorker; the pipeline only holds an immutable gallery
        # (swapped atomically on update) and per-track identity state.
        self.face_worker = face_worker or get_face_worker()
        self.face_policy = IdentityPolicy(
            max_attempts=settings.face_max_attempts, retry_interval=settings.face_retry_interval,
        )
        self.face_min_box_px = settings.face_min_box_px
        # Guards gallery, _face_tracks and _face_generation. Lock order: state_lock -> _face_lock
        # (never take state_lock while holding _face_lock). FaceWorker callbacks take only _face_lock.
        self._face_lock = threading.Lock()
        self.gallery = gallery or FaceGallery.empty()
        self._face_tracks: dict[int, TrackIdentity] = {}
        self._face_generation = 0  # bumped on every reset; results of older jobs are discarded
        self.identity_timeout = 1.0       # seconds a vanished track keeps its identity

        self.person_detection_enabled = bool(person_detection)
        self.face_recognition_enabled = bool(face_recognition)

        # FPS meter
        self.avg_fps = 0
        self.fps_counter = 0
        self.fps_start_time = time.time()

        self.is_running = True
        self._threads = [
            threading.Thread(target=self._worker_loop, name=thread_name or f"pipeline-{camera_id[:8]}",
                             daemon=True),
        ]

    # ==============================================================
    # Lifecycle
    # ==============================================================
    def start(self) -> None:
        if self.event_sink is not None:
            self.event_sink.start()
        self.source.start()
        for t in self._threads:
            t.start()

    def request_stop(self) -> None:
        """Ask the threads to exit (non-blocking, idempotent)."""
        if not self.is_running:
            return
        self.is_running = False
        self.inference.cancel(self.camera_id)  # unblocks a loop waiting on a queued detection
        if self.event_sink is not None:
            self.event_sink.request_stop()   # also interrupts a notification retry backoff
        self.source.close()                  # wakes a blocked read()
        for sink in self.sinks:
            try:
                sink.close()
            except Exception:
                logger.exception("Camera %s: closing a result sink failed", self.camera_id)

    def join(self, timeout: float = 5.0) -> bool:
        """Wait for the threads; True if they all exited."""
        deadline = time.monotonic() + timeout
        for t in self._threads:
            if t is not threading.current_thread() and t.ident is not None:
                t.join(max(0.0, deadline - time.monotonic()))
        alive = [t.name for t in self._threads if t.is_alive()]
        if not self.source.join(max(0.0, deadline - time.monotonic())):
            alive.append(f"source-{self.camera_id[:8]}")
        if self.event_sink is not None and not self.event_sink.join(max(0.0, deadline - time.monotonic())):
            alive.append(f"events-{self.camera_id[:8]}")
        if alive:
            logger.warning("Camera %s: threads still running after %.1f s: %s", self.camera_id, timeout, alive)
        return not alive

    def stop(self, timeout: float = 5.0) -> bool:
        self.request_stop()
        return self.join(timeout)

    def is_alive(self) -> bool:
        """The processing thread is running (False once it exited, e.g. after a crash)."""
        return any(t.is_alive() for t in self._threads)

    def detach_metrics(self) -> None:
        """Drop this camera's per-pipeline gauges (they hold references to the pipeline)."""
        for gauge in (EVENT_QUEUE_DEPTH, MJPEG_VIEWERS, PIPELINE_FPS):
            try:
                gauge.remove(self.camera_id)
            except KeyError:
                pass

    # ==============================================================
    # Hooks for subclasses (StreamRecorder: recording, IDLE handling)
    # ==============================================================
    def _before_read(self) -> None:
        """Called on the pipeline thread before every read."""

    def _on_frame(self, frame, ts: float) -> None:
        """Called with every raw frame before the AI step (nothing drawn on it yet)."""

    def _on_exit(self) -> None:
        """Called on the pipeline thread when the loop ends (also after a crash)."""

    # ==============================================================
    # Main loop
    # ==============================================================
    def _worker_loop(self):
        try:
            self._worker_body()
        except Exception:
            logger.exception("Camera %s: pipeline crashed", self.camera_id)
        finally:
            self._on_exit()

    def _worker_body(self):
        while self.is_running:
            self._before_read()
            with self.state_lock:
                pd_enabled = self.person_detection_enabled
                fr_enabled = self.face_recognition_enabled

            # AI off: only the newest frame matters (the source drops the older ones undecoded).
            sf = self.source.read(0.5, latest=not pd_enabled)
            if sf is None:
                continue
            started = sf.picked_at or time.monotonic()

            self._on_frame(sf.frame, sf.ts)
            self._update_fps()
            FRAMES_PROCESSED.labels(self.camera_id).inc()

            result = self.process(sf.frame, sf.ts, pd_enabled, fr_enabled)
            self._emit_result(result)

            if not pd_enabled:
                # Cap the live view at fixed_fps, counting the time spent on this frame (decoding
                # included). Recordings keep real timestamps.
                remaining = 1 / self.fixed_fps - (time.monotonic() - started)
                if remaining > 0:
                    time.sleep(remaining)

    def process(self, frame, ts: float, pd_enabled: bool, fr_enabled: bool) -> FrameResult:
        """One AI step on ``frame`` (BGR, not modified). Pipeline thread only."""
        if not pd_enabled:
            if self._tracked:  # detection was switched off: forget stale tracks
                self._reset_tracking()
            return FrameResult(self.camera_id, frame, ts, self.frame_id, ai=False, detect=False,
                               fps=self.avg_fps)

        # Detect + track (detection frames only, see class docstring)
        is_detect_frame = self.frame_id % self.frame_skip == 0
        if is_detect_frame:
            detections = self._detect(frame)
            if detections is None:   # no answer: treat it as a frame between detections
                is_detect_frame = False
            else:
                # Always step, even with no detections, so lost tracks age out.
                with stage_timer("track"):
                    self._tracked = self.tracker.update(detections)
        tracked = self._tracked

        polygons = self._current_polygons(frame)

        # Intrusion
        if is_detect_frame:
            for e in self.intrusion_mgr.process(tracked, polygons):
                self._emit_intrusion(e, frame)

        # Face recognition (async, never waits)
        zones_of = self.intrusion_mgr.current_zones
        tracks = [
            TrackResult(track, label, identity, score, list(zones_of.get(track.track_id, ())))
            for track, label, identity, score in self._face_annotate(frame, tracked, fr_enabled, is_detect_frame)
        ]
        seq = self.frame_id
        self.frame_id += 1
        return FrameResult(self.camera_id, frame, ts, seq, ai=True, detect=is_detect_frame,
                           fps=self.avg_fps, tracks=tracks)

    def _emit_result(self, result: FrameResult) -> None:
        for sink in self.sinks:
            try:
                sink.publish(result)
            except Exception as e:
                now = time.monotonic()
                if now - self._sink_error_logged_at >= 10.0:
                    self._sink_error_logged_at = now
                    logger.warning("Camera %s: result sink %s failed: %r", self.camera_id,
                                   type(sink).__name__, e)

    def _reset_tracking(self) -> None:
        self._tracked = []
        self.tracker.reset()
        self.intrusion_mgr.reset()   # ids restart from 1 (BUG-16)

    def _detect(self, frame):
        """Detections for ``frame`` from the shared engine (the "detect" stage is timed there, per
        batch), or None if none came back: request cancelled (pipeline stopping, engine stopped),
        timed out, or the detector failed."""
        try:
            fut = self.inference.submit(self.camera_id, frame, time.time())
            return fut.result(self.inference_timeout).detections
        except CancelledError:
            return None
        except FutureTimeout:
            self.inference.cancel(self.camera_id)
            self._log_detect_problem("detection timed out after %.1f s", self.inference_timeout)
            return None
        except Exception as e:
            self._log_detect_problem("detection failed: %r", e)
            return None

    def _log_detect_problem(self, msg, *args):
        now = time.monotonic()
        if now - self._detect_error_logged_at >= 10.0:  # at most one line per 10 s per camera
            self._detect_error_logged_at = now
            logger.warning("Camera %s: " + msg, self.camera_id, *args)

    # ==============================================================
    # Zones
    # ==============================================================
    def _current_polygons(self, frame):
        h, w = frame.shape[:2]
        with self.state_lock:
            need = self.zone_update_requested or self._zones_size != (h, w)
            if need:
                zones = self.restricted_zones
                # Cleared before scaling: a set_zones() racing with us sets it again → next frame.
                self.zone_update_requested = False
                self._zones_size = (h, w)
        if need:
            polygons = RestrictedZoneService.process_zones(h, w, zones)
            with self.state_lock:
                self.polygons = polygons
        return self.polygons

    def set_zones(self, zones) -> None:
        """Replace the restricted zones (raw rows with normalised ``polygon_points``). Thread-safe."""
        with self.state_lock:
            self.restricted_zones = list(zones or [])
            self.zone_update_requested = True

    # ==============================================================
    # Face recognition (async)
    # ==============================================================
    def _face_step(self, frame, tracked, fr_enabled, is_detect_frame):
        """``[(track, "<label> | ID:<id>")]`` to draw (see ``_face_annotate``)."""
        return [(track, f"{label} | ID:{track.track_id}")
                for track, label, _, _ in self._face_annotate(frame, tracked, fr_enabled, is_detect_frame)]

    def _face_annotate(self, frame, tracked, fr_enabled, is_detect_frame):
        """Submit crops of eligible tracks to the FaceWorker and return
        ``[(track, label, identity name or None, identity score)]`` for the tracks to show.

        Never blocks: ``FaceWorker.submit`` is ``put_nowait`` and results arrive later through
        ``_on_face_result``. Crops are copied because ``frame`` is drawn on afterwards.
        """
        now = time.time()
        out = []
        with self._face_lock:
            gallery = self.gallery
            generation = self._face_generation
            for track in tracked:
                x1, y1, x2, y2 = track.bbox
                tid = track.track_id
                st = self._face_tracks.get(tid)
                if st is None:
                    st = self._face_tracks[tid] = TrackIdentity()
                st.last_seen = now

                if x2 - x1 < self.face_min_box_px or y2 - y1 < self.face_min_box_px:
                    continue

                if not fr_enabled:
                    out.append((track, FR_OFF_LABEL, None, 0.0))
                    continue

                if gallery.is_empty:
                    # Nobody to match against: every face would be Unknown, skip the models.
                    out.append((track, UNKNOWN, None, 0.0))
                    continue

                if is_detect_frame and self.face_policy.should_submit(st, now):
                    h, w = frame.shape[:2]
                    crop = frame[max(0, y1):min(h, y2), max(0, x1):min(w, x2)]
                    if crop.size:
                        self.face_policy.mark_submitted(st, now)
                        job = FaceJob(self.camera_id, tid, crop.copy(), now, gallery,
                                      self._on_face_result, generation)
                        if not self.face_worker.submit(job):
                            self.face_policy.mark_dropped(st)

                confirmed = st.confirmed
                out.append((track, self.face_policy.label(st),
                            confirmed["name"] if confirmed else None,
                            float(confirmed["score"]) if confirmed else 0.0))

            # Forget tracks that vanished (late results for them are then ignored).
            for tid, st in list(self._face_tracks.items()):
                if now - st.last_seen > self.identity_timeout:
                    del self._face_tracks[tid]
        return out

    def _on_face_result(self, job, result):
        """FaceWorker callback (worker thread)."""
        with self._face_lock:
            if job.token != self._face_generation:
                return  # gallery swapped or recognition reset since the crop was taken
            st = self._face_tracks.get(job.track_id)
            if st is None:
                return  # track is gone
            self.face_policy.add_result(st, result, time.time())

    def _reset_face_state(self, gallery=None):
        """Forget every track identity (and optionally swap in a new gallery) atomically."""
        with self._face_lock:
            if gallery is not None:
                self.gallery = gallery
            self._face_generation += 1
            self._face_tracks.clear()

    def set_gallery(self, gallery: FaceGallery) -> None:
        """Swap in a new gallery. No model reload: the stream does not stall. Thread-safe."""
        self._reset_face_state(gallery if gallery is not None else FaceGallery.empty())

    # ==============================================================
    # Events
    # ==============================================================
    def _emit_intrusion(self, e: dict, frame):
        """Hand an IntrusionManager event to the sink. Non-blocking: dedupe + ``put_nowait`` (BUG-6)."""
        if self.event_sink is None:
            return
        with self._face_lock:
            identity = self.face_policy.identity(self._face_tracks.get(e["track_id"]))
        name = identity.get("name")
        known = bool(name) and name != UNKNOWN
        detected = time.time()
        event = IntrusionEvent(
            camera_id=self.camera_id,
            user_id=self.user_id,
            track_id=e["track_id"],
            zone_ids=list(e.get("zone_ids") or [None] * len(e["zones"])),
            zone_names=list(e["zones"]),
            identity_name=name if known else None,
            identity_score=float(identity.get("score") or 0.0) if known else 0.0,
            started_at=utc_from_timestamp(e.get("entered_at") or detected - e.get("duration", 0.0)),
            detected_at=utc_from_timestamp(detected),
            bbox=e.get("bbox"),
        )
        # The frame is copied only if the event passes dedupe: `frame` is drawn on later, the
        # snapshot must be the raw frame.
        publish_event(event, self.event_deduper, self.event_sink, frame=frame)

    # ==============================================================
    # Feature flags
    # ==============================================================
    def set_face_recognition(self, enabled: bool):
        with self.state_lock:
            if enabled and not self.person_detection_enabled:
                self.face_recognition_enabled = False
                return

            self.face_recognition_enabled = enabled

        if not enabled:
            self._reset_face_state()

    def set_person_detection(self, enabled: bool):
        with self.state_lock:
            self.person_detection_enabled = enabled

            if not enabled:
                self.face_recognition_enabled = False

        if not enabled:
            self._reset_face_state()

    # ==============================================================
    # FPS
    # ==============================================================
    def _update_fps(self):
        self.fps_counter += 1
        now = time.time()
        if now - self.fps_start_time >= 1.0:
            self.avg_fps = self.fps_counter / (now - self.fps_start_time)
            if self.is_running:  # stopped: detach_metrics() removed the series, don't re-create it
                PIPELINE_FPS.labels(self.camera_id).set(self.avg_fps)
            self.fps_counter = 0
            self.fps_start_time = now
