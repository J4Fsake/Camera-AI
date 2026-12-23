"""Tracker output shared by intrusion detection, face recognition and drawing."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Track:
    """One confirmed track in the current frame.

    ``bbox`` is ``(x1, y1, x2, y2)`` in integer pixels of the frame the detections came from.
    ``track_id`` is stable for as long as the tracker keeps the object (see ``ByteTrackTracker``).
    """

    track_id: int
    bbox: tuple[int, int, int, int]
    conf: float
    cls: int
