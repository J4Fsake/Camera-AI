"""Where a CameraPipeline gets its frames from.

* ``QueueFrameSource``: JPEG bytes pushed by the camera websocket (API, legacy_ws mode), drop-oldest
  queue of 2, decoded on the pipeline thread (only the frames actually processed are decoded).
* ``RtspFrameSource`` (``app.pipeline.rtsp_source``): H.264 from MediaMTX over RTSP (AI worker).
"""

import abc
import logging
import time
from queue import Empty, Full, Queue
from typing import Optional

import cv2
import numpy as np

from app.core.metrics import FRAMES_DROPPED, stage_timer
from app.pipeline.types import SourceFrame

logger = logging.getLogger(__name__)


class FrameSource(abc.ABC):
    """``read`` is called only by the pipeline thread; ``close`` may be called from any thread and
    must wake a blocked ``read``."""

    def start(self) -> None:
        pass

    @abc.abstractmethod
    def read(self, timeout: float, latest: bool = False) -> Optional[SourceFrame]:
        """Next frame, or None after ``timeout`` seconds / on a wake-up / for an undecodable frame.
        ``latest=True`` skips frames already waiting (the AI-off path only shows the newest)."""

    def clear(self, stage: str = "idle") -> int:
        """Drop frames waiting to be read (camera went IDLE). Returns how many were dropped."""
        return 0

    def close(self) -> None:
        pass

    def join(self, timeout: float = 5.0) -> bool:
        return True


class QueueFrameSource(FrameSource):
    """Websocket ingest: ``push`` runs on the event loop (no decoding there, only a queue put)."""

    def __init__(self, camera_id: str, maxsize: int = 2):
        self.camera_id = camera_id
        self.queue: "Queue" = Queue(maxsize=maxsize)

    def push(self, jpeg: bytes, received_at: float) -> None:
        """Drop-oldest; the pipeline decodes the item it actually processes."""
        item = (jpeg, received_at)
        try:
            if self.queue.full():
                self.queue.get_nowait()
                FRAMES_DROPPED.labels(self.camera_id, "ingest_queue").inc()
            self.queue.put_nowait(item)
        except (Empty, Full):
            pass

    def clear(self, stage: str = "idle") -> int:
        dropped = 0
        while True:
            try:
                if self.queue.get_nowait() is not None:
                    dropped += 1
            except Empty:
                break
        if dropped:
            FRAMES_DROPPED.labels(self.camera_id, stage).inc(dropped)
        return dropped

    def close(self) -> None:
        try:
            self.queue.put_nowait(None)   # wake the pipeline now instead of after its read timeout
        except Full:
            pass

    def read(self, timeout: float, latest: bool = False) -> Optional[SourceFrame]:
        try:
            item = self.queue.get(timeout=timeout)
        except Empty:
            return None
        if item is None:   # close() wake-up
            return None
        picked_at = time.monotonic()
        if latest:
            # Keep only the newest frame (before decoding, so dropped frames cost nothing).
            while True:
                try:
                    newer = self.queue.get_nowait()
                except Empty:
                    break
                if newer is not None:
                    item = newer
                    FRAMES_DROPPED.labels(self.camera_id, "worker_drain").inc()
        frame = self._decode(item[0])
        if frame is None:
            return None
        return SourceFrame(frame, item[1], picked_at)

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
