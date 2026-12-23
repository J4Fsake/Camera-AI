"""Where a CameraPipeline sends each processed frame.

* ``DrawingSink`` (API, legacy_ws): draws the boxes / labels / FPS on the frame and hands it to a
  callback (``StreamRecorder._publish`` → MJPEG ``FrameHub``).
* ``RedisDetectionSink`` (AI worker, ``app.messaging.redis_bus``): one entry per frame in the
  ``detections:<camera_id>`` stream, no drawing (the website draws the overlay, P2-4).

``publish`` runs on the pipeline thread and must not block.
"""

import abc
from typing import Callable, Optional

from app.core.metrics import stage_timer
from app.pipeline.types import FrameResult
from app.utils.frame_drawer import FrameDrawer


class ResultSink(abc.ABC):
    @abc.abstractmethod
    def publish(self, result: FrameResult) -> None: ...

    def close(self) -> None:
        pass


class DrawingSink(ResultSink):
    def __init__(self, publish: Callable, drawer: Optional[FrameDrawer] = None):
        self._publish = publish
        self.drawer = drawer or FrameDrawer()

    def publish(self, result: FrameResult) -> None:
        frame = result.frame
        with stage_timer("draw"):
            for t in result.tracks:
                self.drawer.draw_track(frame, t.track, f"{t.label} | ID:{t.track.track_id}")
            self.drawer.draw_fps(frame, result.fps)
        # `frame` is not touched after this point, so no copy is needed.
        self._publish(frame)

