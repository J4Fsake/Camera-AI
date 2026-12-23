"""Per-camera multi-object tracker (ByteTrack via ``supervision``).

The tracker is independent of the detector: it only consumes detection dicts, so one detector can
later be shared by several cameras (P1-5) while each camera keeps its own tracker state. ByteTrack
uses IoU + a Kalman filter only, no appearance embedder, so it costs well under a millisecond per
update (DeepSORT ran a MobileNet embedder on every frame, PERF-6).

Frame skip contract (see ``StreamRecorder._worker_loop``): call ``update`` once per frame on which
the detector ran, **including** frames with zero detections (that is what ages lost tracks out).
Do not call it on skipped frames with stale detections (BUG-3): reuse the last returned tracks
instead. ``lost_track_buffer`` is therefore counted in ``update`` calls, not in camera frames.
"""

import numpy as np
import supervision as sv

from app.ai.trackers.track import Track


class ByteTrackTracker:
    def __init__(
        self,
        lost_track_buffer: int = 15,
        track_activation_threshold: float = 0.3,
        minimum_matching_threshold: float = 0.8,
        minimum_consecutive_frames: int = 1,
    ):
        """
        lost_track_buffer: number of ``update`` calls a lost track is kept before it is removed
            (a person re-appearing within this window keeps the same ID).
        track_activation_threshold: detections above it are "high" boxes; a new track needs
            ``conf >= threshold + 0.1``. Lower-confidence boxes (> 0.1) are only used to keep
            existing tracks alive (ByteTrack's second association).
        minimum_consecutive_frames: updates an object must be matched before it gets an ID.
        """
        self.lost_track_buffer = lost_track_buffer
        # supervision scales the buffer by frame_rate / 30; frame_rate=30 makes it exactly
        # `lost_track_buffer` updates whatever the camera fps and frame_skip are.
        self._tracker = sv.ByteTrack(
            track_activation_threshold=track_activation_threshold,
            lost_track_buffer=lost_track_buffer,
            minimum_matching_threshold=minimum_matching_threshold,
            frame_rate=30,
            minimum_consecutive_frames=minimum_consecutive_frames,
        )

    def update(self, detections: list[dict]) -> list[Track]:
        """Advance the tracker by one step.

        detections: ``[{"bbox": (x1, y1, x2, y2), "conf": float, "cls": int}, ...]`` (may be empty).
        Returns the tracks matched in this step (lost tracks are not returned).
        """
        if detections:
            dets = sv.Detections(
                xyxy=np.array([d["bbox"] for d in detections], dtype=np.float32).reshape(-1, 4),
                confidence=np.array([d["conf"] for d in detections], dtype=np.float32),
                class_id=np.array([d["cls"] for d in detections], dtype=int),
            )
        else:
            dets = sv.Detections.empty()

        tracked = self._tracker.update_with_detections(dets)
        if len(tracked) == 0 or tracked.tracker_id is None:
            return []

        tracks = []
        for xyxy, conf, cls, tid in zip(
            tracked.xyxy, tracked.confidence, tracked.class_id, tracked.tracker_id
        ):
            if tid is None or tid < 0:
                continue
            x1, y1, x2, y2 = (int(round(v)) for v in xyxy)
            tracks.append(Track(track_id=int(tid), bbox=(x1, y1, x2, y2), conf=float(conf), cls=int(cls)))
        return tracks

    def reset(self) -> None:
        """Drop all tracks and restart IDs at 1."""
        self._tracker.reset()
