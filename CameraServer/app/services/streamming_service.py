import os
import cv2
import json
import logging
import time
import threading
from datetime import datetime
from queue import Queue, Empty


from app.core.config import RECORDINGS_PATH, settings
from app.core.metrics import (
    EVENT_QUEUE_DEPTH, FRAMES_DROPPED, FRAMES_PROCESSED, MJPEG_VIEWERS, PIPELINE_FPS, stage_timer,
)
from app.services.frame_hub import FrameHub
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
    def __init__(self, camera_id: str,
                 frame_skip=None, rotate_seconds=60, fixed_fps=15):

        self.camera_id = camera_id
        self.user_id = CameraRepository.get_user_id(camera_id)
        self.noti_accounts = NotificationAccountRepository.get_by_user_id(self.user_id)
        self.notification_service = NotificationService(self.noti_accounts)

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

        threading.Thread(target=self._worker_loop, daemon=True).start()
        threading.Thread(target=self._event_worker, daemon=True).start()

    # ==============================================================
    # Camera client → push frame
    # ==============================================================
    def push_frame(self, frame_bgr):
        try:
            if self.in_queue.full():
                self.in_queue.get_nowait()
                FRAMES_DROPPED.labels(self.camera_id, "ingest_queue").inc()
            self.in_queue.put_nowait(frame_bgr)
        except:
            pass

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
        tracked = []

        while self.is_running:
            try:
                frame = self.in_queue.get(timeout=0.5)
            except Empty:
                continue

            self._update_fps()
            FRAMES_PROCESSED.labels(self.camera_id).inc()

            with self.state_lock:
                pd_enabled = self.person_detection_enabled
                fr_enabled = self.face_recognition_enabled

            if not pd_enabled:
                if tracked:  # detection was switched off: forget stale tracks
                    tracked = []
                    self.tracker.reset()

                # Drop old frames → keep latest
                while not self.in_queue.empty():
                    try:
                        frame = self.in_queue.get_nowait()
                        FRAMES_DROPPED.labels(self.camera_id, "worker_drain").inc()
                    except Empty:
                        break

                with stage_timer("draw"):
                    self.drawer.draw_fps(frame, self.avg_fps)
                self._write_video(frame)
                self._publish(frame)
                time.sleep(1 / self.fixed_fps)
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

    def _init_writer(self, frame):
        if self.out:
            self.out.release()
            self._update_meta_end()

        date_dir = datetime.now().strftime("%Y-%m-%d")
        self.current_date_dir = os.path.join(self.record_dir, date_dir)
        os.makedirs(self.current_date_dir, exist_ok=True)

        filename = f"record_{datetime.now().strftime('%H%M%S')}.mp4"
        path = os.path.join(self.current_date_dir, filename)

        fourcc = cv2.VideoWriter_fourcc(*'avc1')
        h, w = frame.shape[:2]
        self.out = cv2.VideoWriter(path, fourcc, self.fixed_fps, (w, h), True)

        logger.info("Camera %s: recording started: %s", self.camera_id, path)

        self.current_meta = {
            "start": datetime.now().strftime("%H:%M:%S"),
            "end": None,
            "file": filename
        }
        self._append_meta_file()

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
    def stop(self):
        self.is_running = False
        self.hub.close()
        if self.out:
            self._update_meta_end()
            self.out.release()
