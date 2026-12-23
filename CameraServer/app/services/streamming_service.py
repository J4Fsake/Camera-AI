import os
import logging
import threading
import time

from app.core.config import RECORDINGS_PATH, settings
from app.core.metrics import EVENT_QUEUE_DEPTH, MJPEG_VIEWERS, PIPELINE_FPS, stage_timer
from app.pipeline.camera_pipeline import CameraPipeline
from app.pipeline.sinks import DrawingSink
from app.pipeline.sources import QueueFrameSource
from app.services.frame_hub import FrameHub
from app.services.recorder_lifecycle import RecorderLifecycle, RecorderState
from app.services.segment_writer import SegmentWriter
from app.utils.frame_drawer import FrameDrawer

from app.ai.inference_engine import get_inference_engine
from app.ai.trackers.bytetrack_tracker import ByteTrackTracker

from app.services.event_sink import LocalEventSink
from app.services.face_worker import get_face_worker

from app.database.repositories.camera_repository import CameraRepository

logger = logging.getLogger(__name__)


class StreamRecorder(CameraPipeline):
    """One camera in the API (legacy_ws mode): websocket JPEG queue → ``CameraPipeline`` (AI) →
    MJPEG FrameHub, plus recording and the event sink thread.

    Created by ``CameraManager.get_or_create`` (camera websocket only). Lifecycle (``self.lifecycle``):
    ACTIVE while frames arrive; ``mark_idle`` (disconnect / idle timeout) finalizes the open segment;
    the next frame opens a new one; ``stop`` ends the threads (the worker finalizes its segment on exit).
    Recording (P1-6): the worker hands each raw decoded frame (before boxes / FPS are drawn) with its
    receive timestamp to ``self.segment_writer``, whose own thread encodes and owns the mp4 files;
    only the worker thread talks to the writer (write / finalize / close).
    The AI loop itself lives in ``app.pipeline.camera_pipeline`` and is shared with the AI worker
    process (P2-2, media_server mode).
    """

    def __init__(self, camera_id: str,
                 frame_skip=None, fixed_fps=15, clock=time.monotonic, face_worker=None,
                 inference_engine=None):

        user_id = CameraRepository.get_user_id(camera_id)
        if not user_id:
            from app.services.camera_service import CameraNotFound

            raise CameraNotFound(camera_id)
        self.lifecycle = RecorderLifecycle(clock)
        self._finalize_requested = threading.Event()
        self.camera_info = None

        # Set by CameraManager right after construction (zone cache, gallery cache).
        self.zone_service = None
        self.face_recognition_service = None

        state = CameraRepository.get_state_of_camera(camera_id) or {}

        # Websocket ingest: drop-oldest queue of 2 JPEGs, decoded on the worker thread.
        self.ingest = QueueFrameSource(camera_id, maxsize=2)
        self.in_queue = self.ingest.queue

        self.drawer = FrameDrawer()
        self.last_drawn_frame = None
        # MJPEG fan-out: the worker encodes each frame once (only while someone watches).
        self.hub = FrameHub(camera_id, max_viewers=settings.mjpeg_max_viewers,
                            jpeg_quality=settings.mjpeg_quality)

        # Snapshot → events row → notifications (retries) run on the sink's thread, never here.
        # Its thread only starts in start(), so nothing leaks if the model fails to load below.
        event_sink = LocalEventSink(camera_id)

        super().__init__(
            camera_id, user_id,
            source=self.ingest,
            # Late-bound: tests replace _publish on the instance.
            sinks=[DrawingSink(lambda frame: self._publish(frame), self.drawer)],
            event_sink=event_sink,
            inference_engine=inference_engine or get_inference_engine(),
            face_worker=face_worker or get_face_worker(),
            tracker_factory=ByteTrackTracker,
            frame_skip=frame_skip,
            fixed_fps=fixed_fps,
            person_detection=state.get("person_detection_enabled", False),
            face_recognition=state.get("face_recognition_enabled", False),
            thread_name=f"recorder-{camera_id[:8]}",
        )

        # -----------------------------
        # Recording config
        # -----------------------------
        self.record_dir = os.path.join(RECORDINGS_PATH, camera_id)
        os.makedirs(self.record_dir, exist_ok=True)
        # Its thread starts on the first frame, so nothing leaks if a later init step fails.
        self.segment_writer = SegmentWriter(
            camera_id, self.user_id, self.record_dir,
            segment_seconds=settings.recording_segment_seconds,
            queue_frames=settings.recording_queue_frames,
            crf=settings.recording_crf,
        ) if settings.api_recording_enabled else None  # media_server mode: MediaMTX records

        MJPEG_VIEWERS.labels(camera_id).set_function(lambda: self.hub.viewer_count)
        EVENT_QUEUE_DEPTH.labels(camera_id).set_function(self.event_sink.queue_depth)
        self.start()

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
        self.ingest.push(jpeg, received_at if received_at is not None else time.time())

    def on_connect(self):
        if self.lifecycle.on_connect():
            logger.info("Camera %s: connected (ACTIVE)", self.camera_id)

    def mark_idle(self, reason: str) -> bool:
        """ACTIVE → IDLE: drop frames queued before the disconnect and ask the worker to finalize the
        open segment. Thread-safe, cheap (safe on the event loop). Returns True if the state changed."""
        if not self.lifecycle.go_idle():
            return False
        self.ingest.clear("idle")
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

    # ==============================================================
    # CameraPipeline hooks: IDLE handling + recording
    # ==============================================================
    def _before_read(self):
        if self._finalize_requested.is_set():
            self._finalize_requested.clear()
            self._finalize_segment()
            self._reset_tracking()
            self._reset_face_state()  # track ids restart after a tracker reset

    def _on_frame(self, frame, ts: float):
        # Record the raw frame (no boxes / FPS text, BUG-8), stamped with its receive time (BUG-1).
        self._write_video(frame, ts)

    def _on_exit(self):
        # Encode what is queued and close the open segment before the thread ends.
        if self.segment_writer is not None:
            self.segment_writer.close(timeout=3.0)

    # ==============================================================
    # Zones & embeddings (from the API's caches)
    # ==============================================================
    def update_zones(self):
        if self.zone_service:
            self.set_zones(self.zone_service.get_zones(self.camera_id))
        else:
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

    def get_state_of_camera(self):
        state = CameraRepository.get_state_of_camera(self.camera_id) or {}

        with self.state_lock:
            self.face_recognition_enabled = state.get("face_recognition_enabled", False)
            self.person_detection_enabled = state.get("person_detection_enabled", False)

    # ==============================================================
    # Video writing (P1-6: SegmentWriter, own thread)
    # ==============================================================
    def _write_video(self, frame, received_at: float):
        if self.segment_writer is None:
            return
        with stage_timer("record"):   # copy + enqueue only; encoding is "record_encode"
            self.segment_writer.write(frame, received_at)

    def _finalize_segment(self):
        """Close the open segment once the frames already queued are encoded (camera IDLE).
        Worker thread only; a no-op when no segment is open."""
        if self.segment_writer is not None:
            self.segment_writer.finalize()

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
        self.hub.close()
        super().request_stop()

    def join(self, timeout: float = 5.0) -> bool:
        """Wait for the threads; True if they all exited. A worker stuck past ``timeout`` (very long
        inference) still finalizes its segment when it gets out, unless the process exits first."""
        return super().join(timeout)
