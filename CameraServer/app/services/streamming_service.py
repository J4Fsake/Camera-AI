import os
import cv2
import json
import logging
import time
import threading
from concurrent.futures import CancelledError, TimeoutError as FutureTimeout
from datetime import datetime, timedelta
from queue import Queue, Empty, Full

import numpy as np


from app.core.config import RECORDINGS_PATH, settings
from app.core.metrics import (
    EVENT_QUEUE_DEPTH, FRAMES_DROPPED, FRAMES_PROCESSED, MJPEG_VIEWERS, PIPELINE_FPS, stage_timer,
)
from app.services.frame_hub import FrameHub
from app.services.recorder_lifecycle import RecorderLifecycle, RecorderState
from app.utils.frame_drawer import FrameDrawer
from app.ai.recognizers.face_gallery import FaceGallery

from app.ai.inference_engine import get_inference_engine
from app.ai.trackers.bytetrack_tracker import ByteTrackTracker

from app.services.event_sink import EventDeduper, IntrusionEvent, LocalEventSink, publish_event, utc_from_timestamp
from app.services.face_worker import UNKNOWN, FaceJob, IdentityPolicy, TrackIdentity, get_face_worker
from app.services.intrusion_service import IntrusionManager

from app.database.repositories.camera_repository import CameraRepository

logger = logging.getLogger(__name__)


class StreamRecorder:
    """One camera: ingest queue → worker thread (decode, AI, record, MJPEG) + event sink thread.

    Created by ``CameraManager.get_or_create`` (camera websocket only). Lifecycle (``self.lifecycle``):
    ACTIVE while frames arrive; ``mark_idle`` (disconnect / idle timeout) finalizes the open segment;
    the next frame opens a new one; ``stop`` ends the threads (the worker finalizes its segment on exit).
    The mp4 writer is only ever touched by the worker thread, so it is released exactly once.
    """

    def __init__(self, camera_id: str,
                 frame_skip=None, rotate_seconds=60, fixed_fps=15, clock=time.monotonic, face_worker=None,
                 inference_engine=None):

        self.camera_id = camera_id
        self.user_id = CameraRepository.get_user_id(camera_id)
        if not self.user_id:
            from app.services.camera_service import CameraNotFound

            raise CameraNotFound(camera_id)
        self.lifecycle = RecorderLifecycle(clock)
        self._finalize_requested = threading.Event()

        self.frame_skip = max(1, int(frame_skip or settings.frame_skip))
        self.frame_id = 0

        # -----------------------------
        # Models + Tracker + Intrusion
        # -----------------------------
        # Person detection runs in the process-wide InferenceEngine (ai/inference_engine.py): one
        # model and one scheduler thread for every camera. warmup() loads it once (first recorder;
        # we run in a worker thread, see CameraManager.get_or_create), later recorders reuse it.
        self.inference = inference_engine or get_inference_engine()
        self.inference.warmup()
        self.inference_timeout = settings.inference_timeout_seconds
        self._detect_error_logged_at = 0.0
        # One tracker per camera, independent of the detector. It is only stepped on detection
        # frames, so keep lost tracks ~2 s whatever fixed_fps / frame_skip are.
        self.tracker = ByteTrackTracker(
            lost_track_buffer=max(1, round(2.0 * fixed_fps / self.frame_skip)),
        )
        self.intrusion_mgr = IntrusionManager(hold_seconds=settings.intrusion_hold_seconds,
                                              anchor=settings.intrusion_anchor)
        # Same (camera, zone, identity) → one event per cooldown, whatever the track ids.
        self.event_deduper = EventDeduper(settings.event_cooldown_seconds)
        self.drawer = FrameDrawer()

        # -----------------------------
        # Restricted zones
        # -----------------------------
        self.zone_service = None
        self.restricted_zones = []
        self.polygons = []
        self.zone_update_requested = True

        # -----------------------------
        # Face Recognition (async, see services/face_worker.py)
        # -----------------------------
        # Models live in the process-wide FaceEngine used by the shared FaceWorker; the recorder only
        # holds an immutable gallery (swapped atomically on update) and per-track identity state.
        self.face_recognition_service = None
        self.face_worker = face_worker or get_face_worker()
        self.face_policy = IdentityPolicy(
            max_attempts=settings.face_max_attempts, retry_interval=settings.face_retry_interval,
        )
        self.face_min_box_px = settings.face_min_box_px
        # Guards gallery, _face_tracks and _face_generation. Lock order: state_lock -> _face_lock
        # (never take state_lock while holding _face_lock). FaceWorker callbacks take only _face_lock.
        self._face_lock = threading.Lock()
        self.gallery = FaceGallery.empty()
        self._face_tracks: dict[int, TrackIdentity] = {}
        self._face_generation = 0  # bumped on every reset; results of older jobs are discarded
        self.identity_timeout = 1.0       # seconds a vanished track keeps its identity

        self.face_recognition_enabled = None
        self.person_detection_enabled = None
        self.state_lock = threading.Lock()
        self.get_state_of_camera()

        # -----------------------------
        # Queues
        # -----------------------------
        self.in_queue = Queue(maxsize=2)

        # -----------------------------
        # Recording config
        # -----------------------------
        self.record_dir = os.path.join(RECORDINGS_PATH, camera_id)
        os.makedirs(self.record_dir, exist_ok=True)

        self.fixed_fps = fixed_fps
        self.rotate_seconds = rotate_seconds
        self.frames_per_video = self.fixed_fps * self.rotate_seconds
        self.frame_count_for_rotation = 0
        self.out = None
        self.current_meta = None
        self.current_date_dir = None

        # -----------------------------
        # FPS meter
        # -----------------------------
        self.avg_fps = 0
        self.fps_counter = 0
        self.fps_start_time = time.time()

        self.is_running = True
        self.last_drawn_frame = None
        # MJPEG fan-out: the worker encodes each frame once (only while someone watches).
        self.hub = FrameHub(camera_id, max_viewers=settings.mjpeg_max_viewers,
                            jpeg_quality=settings.mjpeg_quality)
        MJPEG_VIEWERS.labels(camera_id).set_function(lambda: self.hub.viewer_count)

        # Last: it starts a thread of its own, which would leak if a model above failed to load.
        # Snapshot → events row → notifications (retries) run on the sink's thread, never here.
        self.event_sink = LocalEventSink(camera_id)
        EVENT_QUEUE_DEPTH.labels(camera_id).set_function(self.event_sink.queue_depth)

        short = camera_id[:8]
        self._threads = [
            threading.Thread(target=self._worker_loop, name=f"recorder-{short}", daemon=True),
        ]
        self.event_sink.start()
        for t in self._threads:
            t.start()

    # ==============================================================
    # Camera client → push frame
    # ==============================================================
    def push_frame(self, jpeg: bytes, received_at=None):
        """Called on the event loop for every websocket frame: no decoding here, only a queue put.
        Drop-oldest; the worker decodes the item it actually processes."""
        transition = self.lifecycle.on_frame()
        if transition is None:   # stopped
            return
        if transition:
            logger.info("Camera %s: frames resumed (ACTIVE)", self.camera_id)
        item = (jpeg, received_at if received_at is not None else time.time())
        try:
            if self.in_queue.full():
                self.in_queue.get_nowait()
                FRAMES_DROPPED.labels(self.camera_id, "ingest_queue").inc()
            self.in_queue.put_nowait(item)
        except (Empty, Full):
            pass

    def on_connect(self):
        if self.lifecycle.on_connect():
            logger.info("Camera %s: connected (ACTIVE)", self.camera_id)

    def mark_idle(self, reason: str) -> bool:
        """ACTIVE → IDLE: drop frames queued before the disconnect and ask the worker to finalize the
        open segment. Thread-safe, cheap (safe on the event loop). Returns True if the state changed."""
        if not self.lifecycle.go_idle():
            return False
        while True:
            try:
                if self.in_queue.get_nowait() is not None:
                    FRAMES_DROPPED.labels(self.camera_id, "idle").inc()
            except Empty:
                break
        self._finalize_requested.set()
        self.avg_fps = 0
        PIPELINE_FPS.labels(self.camera_id).set(0)
        logger.info("Camera %s: IDLE (%s)", self.camera_id, reason)
        return True

    def status(self) -> dict:
        snap = self.lifecycle.snapshot()
        now = self.lifecycle.now()
        active = snap.state is RecorderState.ACTIVE
        with self.state_lock:
            pd, fr = bool(self.person_detection_enabled), bool(self.face_recognition_enabled)
        return {
            "state": snap.state.value,
            "online": active,
            "last_frame_age_seconds": None if snap.last_frame_at is None else round(now - snap.last_frame_at, 1),
            "fps": round(self.avg_fps, 1) if active else 0.0,
            "viewers": self.hub.viewer_count,
            "person_detection_enabled": pd,
            "face_recognition_enabled": fr,
        }

    def _decode(self, jpeg: bytes):
        try:
            with stage_timer("decode"):
                frame = cv2.imdecode(np.frombuffer(jpeg, dtype=np.uint8), cv2.IMREAD_COLOR)
        except Exception as e:
            logger.warning("Camera %s: frame decode error: %s", self.camera_id, e)
            frame = None
        if frame is None:
            FRAMES_DROPPED.labels(self.camera_id, "decode").inc()
        return frame

    # ==============================================================
    # Main loop
    # ==============================================================
    def _worker_loop(self):
        """Per-camera processing loop.

        Frame skip trade-off: YOLO + ByteTrack run on every ``frame_skip``-th frame only. On the
        frames in between the tracker is NOT stepped (feeding it stale detections dragged boxes back
        to old positions, BUG-3); the last tracks are reused as-is, so drawn boxes lag the person by
        up to ``frame_skip - 1`` frames, and intrusion checks / face recognition attempts happen only
        on detection frames, where the boxes match the pixels. ``frame_skip=1`` removes the lag at
        the cost of one inference per frame.
        """
        try:
            self._worker_body()
        except Exception:
            logger.exception("Camera %s: worker crashed", self.camera_id)
        finally:
            # The only place besides rotation / mark_idle that releases the writer: same thread.
            self._finalize_segment()

    def _worker_body(self):
        tracked = []

        while self.is_running:
            if self._finalize_requested.is_set():
                self._finalize_requested.clear()
                self._finalize_segment()
                tracked = []
                self.tracker.reset()
                self._reset_face_state()  # track ids restart after a tracker reset
                self.intrusion_mgr.reset()   # ids restart from 1 (BUG-16)

            try:
                item = self.in_queue.get(timeout=0.5)
            except Empty:
                continue
            if item is None:   # stop() wake-up
                continue

            started = time.monotonic()
            with self.state_lock:
                pd_enabled = self.person_detection_enabled
                fr_enabled = self.face_recognition_enabled

            if not pd_enabled:
                # Drop old frames → keep latest (before decoding, so dropped frames cost nothing)
                while True:
                    try:
                        newer = self.in_queue.get_nowait()
                    except Empty:
                        break
                    if newer is not None:
                        item = newer
                        FRAMES_DROPPED.labels(self.camera_id, "worker_drain").inc()

            frame = self._decode(item[0])
            if frame is None:
                continue

            self._update_fps()
            FRAMES_PROCESSED.labels(self.camera_id).inc()

            if not pd_enabled:
                if tracked:  # detection was switched off: forget stale tracks
                    tracked = []
                    self.tracker.reset()
                    self.intrusion_mgr.reset()   # ids restart from 1 (BUG-16)

                with stage_timer("draw"):
                    self.drawer.draw_fps(frame, self.avg_fps)
                self._write_video(frame)
                self._publish(frame)
                # Cap at fixed_fps (the recording is written at that rate, see P1-6), counting the time
                # spent on this frame: since decoding moved here, a flat sleep(1/fps) fell below 15 fps.
                remaining = 1 / self.fixed_fps - (time.monotonic() - started)
                if remaining > 0:
                    time.sleep(remaining)
                continue

            if pd_enabled:

                # Detect + track (detection frames only, see docstring)
                is_detect_frame = self.frame_id % self.frame_skip == 0
                if is_detect_frame:
                    detections = self._detect(frame)
                    if detections is None:   # no answer: treat it as a frame between detections
                        is_detect_frame = False
                    else:
                        # Always step, even with no detections, so lost tracks age out.
                        with stage_timer("track"):
                            tracked = self.tracker.update(detections)

                # Zones
                with self.state_lock:
                    zone_need_update = self.zone_update_requested

                if zone_need_update:
                    h, w = frame.shape[:2]
                    polygons = self.zone_service.process_zones(
                        h, w, self.restricted_zones
                    )

                    with self.state_lock:
                        self.polygons = polygons
                        self.zone_update_requested = False

                # -----------------------------
                # Intrusion
                # -----------------------------
                events = self.intrusion_mgr.process(tracked, self.polygons) if is_detect_frame else []
                for e in events:
                    self._emit_intrusion(e, frame)

                # -----------------------------
                # Face recognition (async, never waits) + draw
                # -----------------------------
                labelled = self._face_step(frame, tracked, fr_enabled, is_detect_frame)
                with stage_timer("draw"):
                    for track, label in labelled:
                        self.drawer.draw_track(frame, track, label)

            with stage_timer("draw"):
                self.drawer.draw_fps(frame, self.avg_fps)
            self._write_video(frame)

            self.frame_id += 1
            self._publish(frame)

    def _detect(self, frame):
        """Detections for ``frame`` from the shared engine (the "detect" stage is timed there, per
        batch), or None if none came back: request cancelled (recorder stopping, engine stopped),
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
    # Face recognition (async)
    # ==============================================================
    def _face_step(self, frame, tracked, fr_enabled, is_detect_frame):
        """Submit crops of eligible tracks to the FaceWorker and return ``[(track, label)]`` to draw.

        Never blocks: ``FaceWorker.submit`` is ``put_nowait`` and results arrive later through
        ``_on_face_result``. Crops are copied because ``frame`` is drawn on afterwards.
        """
        now = time.time()
        labelled = []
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
                    labelled.append((track, f"FR-OFF | ID:{tid}"))
                    continue

                if gallery.is_empty:
                    # Nobody to match against: every face would be Unknown, skip the models.
                    labelled.append((track, f"Unknown | ID:{tid}"))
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

                labelled.append((track, f"{self.face_policy.label(st)} | ID:{tid}"))

            # Forget tracks that vanished (late results for them are then ignored).
            for tid, st in list(self._face_tracks.items()):
                if now - st.last_seen > self.identity_timeout:
                    del self._face_tracks[tid]
        return labelled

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

    # ==============================================================
    # EVENTS
    # ==============================================================
    def _emit_intrusion(self, e: dict, frame):
        """Hand an IntrusionManager event to the sink. Non-blocking: dedupe + ``put_nowait`` (BUG-6)."""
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
        # The frame is copied only if the event passes dedupe: `frame` is drawn on later in this loop,
        # the snapshot must be the raw frame.
        publish_event(event, self.event_deduper, self.event_sink, frame=frame)

    # ==============================================================
    # Zones & embeddings (GIỮ NGUYÊN)
    # ==============================================================
    def update_zones(self):
        if self.zone_service:
            self.restricted_zones = self.zone_service.get_zones(self.camera_id)
            self.polygons = []

        with self.state_lock:
            self.zone_update_requested = True


    def load_zones(self):
        if self.zone_service:
            self.zone_service.load_zones(self.camera_id)


    def load_embeddings(self):
        if self.face_recognition_service:
            self.face_recognition_service.load_embeddings(self.camera_id)


    def update_embeddings(self):
        """Swap in the camera's current gallery. No model reload: the stream does not stall."""
        if self.face_recognition_service:
            self._reset_face_state(self.face_recognition_service.get_gallery(self.camera_id))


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


    def get_state_of_camera(self):
        state = CameraRepository.get_state_of_camera(self.camera_id) or {}

        with self.state_lock:
            self.face_recognition_enabled = state.get("face_recognition_enabled", False)
            self.person_detection_enabled = state.get("person_detection_enabled", False)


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

    # ==============================================================
    # Video writing (GIỮ NGUYÊN)
    # ==============================================================
    def _write_video(self, frame):
        with stage_timer("record"):
            if self.out is None or self.frame_count_for_rotation >= self.frames_per_video:
                self._init_writer(frame)
                self.frame_count_for_rotation = 0
            self.out.write(frame)
            self.frame_count_for_rotation += 1

    def _finalize_segment(self):
        """Release the open writer (moov atom written, file playable) and set ``end`` in meta.json.
        Worker thread only; a no-op when no segment is open."""
        out = self.out
        self.frame_count_for_rotation = 0
        if out is None:
            return
        try:
            out.release()
        except Exception:
            logger.exception("Camera %s: releasing the video writer failed", self.camera_id)
        try:
            self._update_meta_end()
        except Exception:
            logger.exception("Camera %s: updating meta.json failed", self.camera_id)
        if self.current_meta:
            logger.info("Camera %s: segment finalized: %s", self.camera_id, self.current_meta.get("file"))
        self.current_meta = None
        self.out = None   # last, so "out is None" means the file and meta.json are complete

    def _init_writer(self, frame):
        self._finalize_segment()

        now = datetime.now()
        date_dir = now.strftime("%Y-%m-%d")
        self.current_date_dir = os.path.join(self.record_dir, date_dir)
        os.makedirs(self.current_date_dir, exist_ok=True)

        # A reconnect within the same second (segment finalized on disconnect, new one opened) must not
        # overwrite the previous file: take the next free second (names stay record_HHMMSS.mp4).
        taken = self._meta_files()
        start = now
        for _ in range(60):
            filename = f"record_{start.strftime('%H%M%S')}.mp4"
            path = os.path.join(self.current_date_dir, filename)
            free = filename not in taken and not os.path.exists(path)
            if free or start.date() != now.date():
                break
            start += timedelta(seconds=1)

        fourcc = cv2.VideoWriter_fourcc(*'avc1')
        h, w = frame.shape[:2]
        self.out = cv2.VideoWriter(path, fourcc, self.fixed_fps, (w, h), True)

        logger.info("Camera %s: recording started: %s", self.camera_id, path)

        self.current_meta = {
            "start": now.strftime("%H:%M:%S"),
            "end": None,
            "file": filename
        }
        self._append_meta_file()

    def _meta_files(self) -> set:
        """File names already listed in today's meta.json (a writer that failed to open leaves no file)."""
        try:
            with open(os.path.join(self.current_date_dir, "meta.json"), "r", encoding="utf-8") as f:
                return {item.get("file") for item in json.load(f) if isinstance(item, dict)}
        except (OSError, ValueError, TypeError):
            return set()

    def _append_meta_file(self):
        meta_path = os.path.join(self.current_date_dir, "meta.json")
        data = []
        if os.path.exists(meta_path):
            try:
                data = json.load(open(meta_path, "r", encoding="utf-8"))
            except:
                pass
        data.append(self.current_meta)
        json.dump(data, open(meta_path, "w", encoding="utf-8"), indent=2)

    def _update_meta_end(self):
        if not self.current_meta:
            return

        # Cập nhật end trong RAM
        self.current_meta["end"] = datetime.now().strftime("%H:%M:%S")

        # Cập nhật lại file meta.json
        meta_path = os.path.join(self.current_date_dir, "meta.json")
        data = []
        if os.path.exists(meta_path):
            try:
                with open(meta_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except:
                pass

        # Tìm entry hiện tại và update end
        for item in data:
            if item["file"] == self.current_meta["file"]:
                item["end"] = self.current_meta["end"]
                break

        # Ghi lại file
        with open(meta_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)


    # ==============================================================
    # MJPEG streaming
    # ==============================================================
    def _publish(self, frame):
        # `frame` is not touched after this point, so no copy is needed.
        self.last_drawn_frame = frame
        self.hub.publish_bgr(frame)

    # ==============================================================
    # Stop
    # ==============================================================
    def request_stop(self):
        """Ask the threads to exit (non-blocking). The worker finalizes its segment on the way out;
        MJPEG viewers' iterators end (hub closed)."""
        if not self.lifecycle.stop():
            return
        self.is_running = False
        self.inference.cancel(self.camera_id)  # unblocks a worker waiting on a queued detection
        self.hub.close()
        self.event_sink.request_stop()   # also interrupts a notification retry backoff
        try:
            self.in_queue.put_nowait(None)   # wake the worker now instead of after its 0.5 s timeout
        except Full:
            pass

    def join(self, timeout: float = 5.0) -> bool:
        """Wait for the threads; True if they all exited. A worker stuck past ``timeout`` (very long
        inference) still finalizes its segment when it gets out, unless the process exits first."""
        deadline = time.monotonic() + timeout
        for t in self._threads:
            if t is not threading.current_thread():
                t.join(max(0.0, deadline - time.monotonic()))
        sink_done = self.event_sink.join(max(0.0, deadline - time.monotonic()))
        alive = [t.name for t in self._threads if t.is_alive()]
        if not sink_done:
            alive.append(f"events-{self.camera_id[:8]}")
        if alive:
            logger.warning("Camera %s: threads still running after %.1f s: %s", self.camera_id, timeout, alive)
        return not alive

    def stop(self, timeout: float = 5.0) -> bool:
        self.request_stop()
        return self.join(timeout)

    def detach_metrics(self):
        """Drop this camera's per-recorder gauges (they hold references to the recorder)."""
        for gauge in (EVENT_QUEUE_DEPTH, MJPEG_VIEWERS, PIPELINE_FPS):
            try:
                gauge.remove(self.camera_id)
            except KeyError:
                pass
