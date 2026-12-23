"""Values passed between a FrameSource, the CameraPipeline and its ResultSinks."""

from dataclasses import dataclass, field
from typing import Optional

import numpy as np

from app.ai.trackers.track import Track


@dataclass(slots=True)
class SourceFrame:
    """A decoded BGR frame and its wall-clock timestamp (``time.time()`` seconds)."""

    frame: np.ndarray
    ts: float
    picked_at: float = 0.0    # time.monotonic() when the pipeline took it (0 = unknown); paces the AI-off loop


@dataclass(slots=True)
class TrackResult:
    """One track as shown to viewers: the box plus what the pipeline knows about it."""

    track: Track
    label: str                       # text drawn on the box (name / "Unknown" / "Recognizing..." / "FR-OFF")
    identity: Optional[str] = None   # confirmed name, None when not (yet) recognised
    identity_score: float = 0.0
    zones: list = field(default_factory=list)   # ids (or names) of the zones the anchor point is in


@dataclass(slots=True)
class FrameResult:
    """Output of one pipeline step. ``frame`` is the raw decoded frame; sinks may draw on it (they run
    after recording and after the event snapshot was copied)."""

    camera_id: str
    frame: np.ndarray
    ts: float                 # timestamp of the frame (source clock, wall time)
    seq: int                  # frames processed with AI on (detection frame counter)
    ai: bool                  # person detection was on for this frame
    detect: bool              # boxes come from a detection on THIS frame (else reused from an earlier one)
    fps: float
    tracks: list = field(default_factory=list)   # [TrackResult]

    @property
    def height(self) -> int:
        return int(self.frame.shape[0])

    @property
    def width(self) -> int:
        return int(self.frame.shape[1])
