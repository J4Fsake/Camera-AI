import os
import cv2
import json
import logging
import time
import threading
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
from app.ai.recognizers.uniface_recognizer import FaceRecognizer

from app.ai.detectors.yolo_detector import Yolo_Detect
from app.ai.trackers.bytetrack_tracker import ByteTrackTracker

from app.services.file_service import FileLoader
from app.services.intrusion_service import IntrusionManager
from app.services.notification_service import NotificationService

from app.database.repositories.camera_repository import CameraRepository
from app.database.repositories.notification_account_repository import NotificationAccountRepository

logger = logging.getLogger(__name__)


class StreamRecorder:
    """One camera: ingest queue → worker thread (decode, AI, record, MJPEG) + event thread.

    Created by ``CameraManager.get_or_create`` (camera websocket only). Lifecycle (``self.lifecycle``):
    ACTIVE while frames arrive; ``mark_idle`` (disconnect / idle timeout) finalizes the open segment;
    the next frame opens a new one; ``stop`` ends the threads (the worker finalizes its segment on exit).
    The mp4 writer is only ever touched by the worker thread, so it is released exactly once.
    """

    def __init__(self, camera_id: str,
                 frame_skip=None, rotate_seconds=60, fixed_fps=15, clock=time.monotonic):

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
        self.model = Yolo_Detect(str(settings.yolo_model_path))
        # One tracker per camera, independent of the detector. It is only stepped on detection
        # frames, so keep lost tracks ~2 s whatever fixed_fps / frame_skip are.
        self.tracker = ByteTrackTracker(
            lost_track_buffer=max(1, round(2.0 * fixed_fps / self.frame_skip)),
        )
        self.intrusion_mgr = IntrusionManager(hold_seconds=2.0)
        self.drawer = FrameDrawer()

        # -----------------------------
        # Restricted zones
        # -----------------------------
        self.zone_service = None
        self.restricted_zones = []
        self.polygons = []
        self.zone_update_requested = True

        # -----------------------------
        # Face Recognition
        # -----------------------------
        self.face_recognition_service = None
        self.known_face_embeddings = {}
        self.recognizer = FaceRecognizer({}, threshold=0.5)
        self.embedding_update_requested = True

        # Track → identity
        self.track_identities = {}        # {track_id: {name, score}}
        self.track_last_seen = {}         # {track_id: timestamp}
        self.identity_timeout = 1.0       # seconds
        self.identity_retry_interval = 2.0
        self.identity_last_try = {}

        self.face_recognition_enabled = None
        self.person_detection_enabled = None
        self.state_lock = threading.Lock()
        self.get_state_of_camera()

        # -----------------------------
        # Queues
        # -----------------------------
        self.in_queue = Queue(maxsize=2)
        self.event_queue = Queue(maxsize=50)
        EVENT_QUEUE_DEPTH.labels(camera_id).set_function(self.event_queue.qsize)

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
        self.noti_accounts = NotificationAccountRepository.get_by_user_id(self.user_id)
        self.notification_service = NotificationService(self.noti_accounts)

        short = camera_id[:8]
        self._threads = [
            threading.Thread(target=self._worker_loop, name=f"recorder-{short}", daemon=True),
            threading.Thread(target=self._event_worker, name=f"events-{short}", daemon=True),
        ]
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
                    with stage_timer("detect"):
                        detections = self.model.detect(frame)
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

                # Reload embeddings → recreate recognizer (IMMUTABLE)
                with self.state_lock:
                    emb_need_update = self.embedding_update_requested
                    known_embeddings = self.known_face_embeddings

                if emb_need_update:
                    recognizer = FaceRecognizer(known_embeddings, threshold=0.5)

                    with self.state_lock:
                        self.recognizer = recognizer
                        self.embedding_update_requested = False

                # -----------------------------
                # Intrusion
                # -----------------------------
                events = self.intrusion_mgr.process(tracked, self.polygons) if is_detect_frame else []
                for e in events:
                    tid = e["track_id"]
                    e["identity"] = self.track_identities.get(
                        tid, {"name": "Unknown", "score": 0.0}
                    )
                    e["frame"] = frame.copy()
                    self.event_queue.put(e)

                # -----------------------------
                # Draw + Face recognition
                # -----------------------------
                now = time.time()
                current_ids = set()

                for track in tracked:
                    x1, y1, x2, y2 = track.bbox
                    track_id = track.track_id
                    current_ids.add(track_id)

                    self.track_last_seen[track_id] = now

                    w, h = x2 - x1, y2 - y1
                    if w < 40 or h < 40:
                        continue

                    if fr_enabled and is_detect_frame:
                        last_try = self.identity_last_try.get(track_id, 0)

                        need_recognize = (
                            track_id not in self.track_identities or
                            (
                                self.track_identities[track_id]["name"] == "Unknown"
                                and now - last_try > self.identity_retry_interval
                            )
                        )

                        if need_recognize:
                            with stage_timer("face"):
                                person = self.recognizer.recognize_face_in_bbox(
                                    frame, (x1, y1, x2, y2)
                                )

                            self.identity_last_try[track_id] = now

                            if person:
                                self.track_identities[track_id] = person
                            elif track_id not in self.track_identities:
                                # cache Unknown để KHÔNG gọi lại mỗi frame
                                self.track_identities[track_id] = {
                                    "name": "Unknown",
                                    "score": 0.0
                                }


                    if fr_enabled:
                        identity = self.track_identities.get(
                            track_id, {"name": "Unknown", "score": 0.0}
                        )
                    else:
                        identity = {"name": "FR-OFF", "score": 0.0}

                    label = f'{identity["name"]} | ID:{track_id}'
                    with stage_timer("draw"):
                        self.drawer.draw_track(frame, track, label)

                # -----------------------------
                # Cleanup disappeared tracks (with timeout)
                # -----------------------------
                for tid, ts in list(self.track_last_seen.items()):
                    if now - ts > self.identity_timeout:
                        self.track_last_seen.pop(tid, None)
                        self.track_identities.pop(tid, None)

            with stage_timer("draw"):
                self.drawer.draw_fps(frame, self.avg_fps)
            self._write_video(frame)

            self.frame_id += 1
            self._publish(frame)

    # ==============================================================
    # EVENT WORKER
    # ==============================================================
    def _event_worker(self):
        while self.is_running:
            if not self.person_detection_enabled:
                time.sleep(0.2)
                continue

            try:
                e = self.event_queue.get(timeout=0.5)
            except Empty:
                continue

            identity = e.get("identity", {})
            name = identity.get("name", "Unknown")
            zones = ", ".join(e["zones"])

            image_path = FileLoader.save_image(e["frame"], self.camera_id)

            msg = (
                f"Người lạ xâm nhập vào zone: {zones}"
                if name == "Unknown"
                else f"{name} đã đi vào zone: {zones}"
            )

            self.notification_service.intrusion_warning(
                msg, image_path,
                key=f'{self.camera_id}:{e["track_id"]}'
            )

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
        if self.face_recognition_service:
            self.known_face_embeddings = (
                self.face_recognition_service.get_embeddings(self.camera_id)
            )
            self.track_identities.clear()
            self.track_last_seen.clear()
            
            with self.state_lock:
                self.embedding_update_requested = True


    def set_face_recognition(self, enabled: bool):
        with self.state_lock:
            if enabled and not self.person_detection_enabled:
                self.face_recognition_enabled = False
                return

            self.face_recognition_enabled = enabled

            if not enabled:
                self.track_identities.clear()
                self.identity_last_try.clear()


    def set_person_detection(self, enabled: bool):
        with self.state_lock:
            self.person_detection_enabled = enabled

            if not enabled:
                self.face_recognition_enabled = False

                # clear state
                self.track_identities.clear()
                self.identity_last_try.clear()
                self.track_last_seen.clear()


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
        self.hub.close()
        self.notification_service.stop()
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
        alive = [t.name for t in self._threads if t.is_alive()]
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
