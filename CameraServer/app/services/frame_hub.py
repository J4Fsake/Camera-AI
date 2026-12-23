"""Per-camera MJPEG broadcast hub: one producer thread, many async viewers, latest-value semantics.

The recorder's worker thread calls ``publish_bgr(frame)`` once per processed frame. The frame is
JPEG-encoded **once**, and only while at least one viewer is connected. Every viewer is an async
iterator (``frames()``) that waits on its own ``asyncio.Event``; ``publish`` wakes the viewers through
``loop.call_soon_threadsafe`` so the event loop is never blocked and never polled.

There is no per-viewer queue: a viewer always takes the newest frame, so a slow viewer skips the
frames in between (natural drop-oldest) and costs at most one reference to the latest frame.
"""

import asyncio
import threading
import time
from dataclasses import dataclass
from typing import AsyncIterator, Optional

import cv2

from app.core.metrics import stage_timer

BOUNDARY = "frame"
MEDIA_TYPE = f"multipart/x-mixed-replace; boundary={BOUNDARY}"


def mjpeg_part(jpeg: bytes) -> bytes:
    """One multipart chunk. Content-Length lets clients cut the part without waiting for the next one."""
    return (
        b"--" + BOUNDARY.encode() + b"\r\nContent-Type: image/jpeg\r\nContent-Length: "
        + str(len(jpeg)).encode() + b"\r\n\r\n" + jpeg + b"\r\n"
    )


@dataclass(frozen=True)
class Frame:
    seq: int      # strictly increasing per hub, starts at 1
    part: bytes   # complete multipart chunk, shared by every viewer
    ts: float     # time.monotonic() at publish


def _wake(events) -> None:
    for ev in events:
        ev.set()


class FrameHub:
    def __init__(self, camera_id: str, max_viewers: int = 0, jpeg_quality: int = 80):
        self.camera_id = camera_id
        self.max_viewers = max_viewers          # 0 = unlimited
        self.jpeg_quality = jpeg_quality
        self._lock = threading.Lock()
        self._seq = 0
        self._latest: Optional[Frame] = None
        self._closed = False
        # one entry per connected viewer: its wake-up event -> the loop that owns the event
        self._waiters: dict[asyncio.Event, asyncio.AbstractEventLoop] = {}

    # ------------------------------------------------------------------ producer (worker thread)
    @property
    def viewer_count(self) -> int:
        return len(self._waiters)

    def is_full(self) -> bool:
        return bool(self.max_viewers) and self.viewer_count >= self.max_viewers

    def latest(self) -> Optional[Frame]:
        return self._latest

    def publish_bgr(self, frame_bgr) -> bool:
        """Encode + publish ``frame_bgr`` if anyone is watching. Returns False when skipped."""
        if not self._waiters:
            return False
        with stage_timer("encode_mjpeg"):
            ok, buf = cv2.imencode(".jpg", frame_bgr, [cv2.IMWRITE_JPEG_QUALITY, self.jpeg_quality])
        if not ok:
            return False
        self.publish(buf.tobytes())
        return True

    def publish(self, jpeg: bytes) -> int:
        """Store ``jpeg`` as the newest frame and wake every viewer. Thread-safe; returns its seq."""
        part = mjpeg_part(jpeg)
        with self._lock:
            self._seq += 1
            seq = self._seq
            self._latest = Frame(seq, part, time.monotonic())
            waiters = list(self._waiters.items())
        self._notify(waiters)
        return seq

    def close(self) -> None:
        """End every viewer's ``frames()`` iterator (recorder stopped)."""
        with self._lock:
            self._closed = True
            waiters = list(self._waiters.items())
        self._notify(waiters)

    def _notify(self, waiters) -> None:
        by_loop: dict[asyncio.AbstractEventLoop, list[asyncio.Event]] = {}
        for ev, loop in waiters:
            by_loop.setdefault(loop, []).append(ev)
        for loop, events in by_loop.items():
            try:
                loop.call_soon_threadsafe(_wake, events)
            except RuntimeError:
                # The loop is closed: its viewers can never run their cleanup, so forget them here
                # (otherwise viewer_count would leak and frames would be encoded for nobody).
                with self._lock:
                    for ev in events:
                        self._waiters.pop(ev, None)

    # ------------------------------------------------------------------ consumers (event loop)
    def _add_waiter(self, ev: asyncio.Event, loop: asyncio.AbstractEventLoop) -> bool:
        with self._lock:
            if self._closed or (self.max_viewers and len(self._waiters) >= self.max_viewers):
                return False
            if not self._waiters:
                self._latest = None   # nobody watched, so the stored frame is stale: wait for a fresh one
            self._waiters[ev] = loop
            return True

    def _remove_waiter(self, ev: asyncio.Event) -> None:
        with self._lock:
            self._waiters.pop(ev, None)

    async def frames(self, max_fps: Optional[float] = None,
                     poll_timeout: float = 1.0) -> AsyncIterator[Optional[Frame]]:
        """Yield each new frame (newest only, ``seq`` strictly increasing).

        Yields ``None`` after ``poll_timeout`` seconds without a frame so the caller can check for a
        disconnected client or a closed stream. ``max_fps`` caps the rate for this viewer only.
        Returns immediately if the hub is full or closed. Use with ``contextlib.aclosing``.
        """
        loop = asyncio.get_running_loop()
        ev = asyncio.Event()
        if not self._add_waiter(ev, loop):
            return
        min_interval = 1.0 / max_fps if max_fps else 0.0
        next_due = 0.0
        last_seq = 0
        try:
            while not self._closed:
                if min_interval:
                    delay = next_due - loop.time()
                    if delay > 0:
                        await asyncio.sleep(delay)
                ev.clear()
                frame = self._latest
                if frame is None or frame.seq <= last_seq:
                    try:
                        async with asyncio.timeout(poll_timeout):
                            await ev.wait()
                    except TimeoutError:
                        yield None
                    continue
                last_seq = frame.seq
                if min_interval:
                    next_due = loop.time() + min_interval
                yield frame
        finally:
            self._remove_waiter(ev)
