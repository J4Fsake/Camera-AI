"""Recorder lifecycle state machine (no I/O, injectable clock so it can be tested with a fake one).

    IDLE ──frame / camera connect──▶ ACTIVE ──ws disconnect / no frame for idle_timeout──▶ IDLE
      └────────── IDLE for evict_after, no camera connected (CameraManager) ──────────▶ STOPPED

``STOPPED`` is final: the recorder's threads are gone and it has been removed from the manager.
The transitions only flip state; the side effects (finalize the mp4 segment, stop threads) are done by
``StreamRecorder`` and ``CameraManager`` according to the return values.
"""

import threading
import time
from dataclasses import dataclass
from enum import Enum
from typing import Callable, Optional


class RecorderState(str, Enum):
    ACTIVE = "active"    # camera is sending frames, a segment is (or will be) open
    IDLE = "idle"        # camera gone or silent, segment finalized, threads still up
    STOPPED = "stopped"  # threads stopped, removed from the manager


@dataclass(frozen=True)
class LifecycleSnapshot:
    state: RecorderState
    since: float                    # clock() of the last state change
    last_frame_at: Optional[float]  # clock() of the last frame, None if none yet


class RecorderLifecycle:
    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        now = clock()
        self._state = RecorderState.IDLE
        self._since = now
        self._last_activity = now          # last frame or connect, drives idle_timeout
        self._last_frame_at: Optional[float] = None

    @property
    def state(self) -> RecorderState:
        return self._state

    def now(self) -> float:
        return self._clock()

    def snapshot(self) -> LifecycleSnapshot:
        with self._lock:
            return LifecycleSnapshot(self._state, self._since, self._last_frame_at)

    def _activate(self, now: float) -> bool:
        self._last_activity = now
        if self._state is RecorderState.IDLE:
            self._state = RecorderState.ACTIVE
            self._since = now
            return True
        return False

    def on_connect(self) -> bool:
        """Camera websocket attached. Returns True on IDLE → ACTIVE."""
        with self._lock:
            if self._state is RecorderState.STOPPED:
                return False
            return self._activate(self._clock())

    def on_frame(self) -> Optional[bool]:
        """A frame arrived. Returns True on IDLE → ACTIVE, False if already ACTIVE, None if STOPPED
        (the frame must be dropped)."""
        with self._lock:
            if self._state is RecorderState.STOPPED:
                return None
            now = self._clock()
            self._last_frame_at = now
            return self._activate(now)

    def go_idle(self) -> bool:
        """ACTIVE → IDLE (disconnect or idle timeout). Returns True if the state changed, i.e. the open
        segment has to be finalized."""
        with self._lock:
            if self._state is not RecorderState.ACTIVE:
                return False
            self._state = RecorderState.IDLE
            self._since = self._clock()
            return True

    def silent_for(self) -> float:
        """Seconds since the last frame / connect (meaningful while ACTIVE)."""
        with self._lock:
            return self._clock() - self._last_activity

    def idle_for(self) -> Optional[float]:
        """Seconds spent IDLE so far, or None if not IDLE."""
        with self._lock:
            if self._state is not RecorderState.IDLE:
                return None
            return self._clock() - self._since

    def stop(self) -> bool:
        """Any state → STOPPED. Returns True the first time only."""
        with self._lock:
            if self._state is RecorderState.STOPPED:
                return False
            self._state = RecorderState.STOPPED
            self._since = self._clock()
            return True
