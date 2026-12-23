"""RTSP frame source for the AI worker: PyAV reads ``rtsp://<mediamtx>:8554/cam/<id>`` over TCP.

One reader thread per camera demuxes + decodes every frame (H.264 needs every frame decoded) and keeps
only the newest one; the pipeline thread takes it with ``read`` and converts it to BGR (frames the
pipeline never takes are never converted). Frames replaced before being taken are counted as
``camera_frames_dropped_total{stage="source_replaced"}``.

Timestamps: the frame's PTS (``frame.time``, seconds) is mapped to wall time, ``ts = anchor + pts``, so
intervals follow the camera's clock. ``anchor`` is the smallest ``arrival - pts`` seen on the connection:
the first frames often arrive late (probing, buffered GOP), and anchoring on them would put later
timestamps in the future; the minimum is the least-delayed frame, so ``ts <= arrival`` always. When a
frame's offset exceeds the anchor by more than ``max_drift`` (PTS reset, publisher restart without a
reconnect) the anchor is re-taken.

Connection loss / end of stream / open failure → reconnect with exponential backoff
(``backoff_initial`` doubling up to ``backoff_max``, reset once a connection delivered frames).
``timeout=(open, read)`` makes PyAV give up on a silent server, so ``close`` + ``join`` always return
within about ``read_timeout`` seconds.
"""

import logging
import re
import threading
import time
from typing import Callable, Optional

from app.core.metrics import FRAMES_DROPPED, FRAMES_RECEIVED, RTSP_RECONNECTS, stage_timer
from app.pipeline.sources import FrameSource
from app.pipeline.types import SourceFrame

logger = logging.getLogger(__name__)

_CREDENTIALS = re.compile(r"(rtsp://)[^/@]*@", re.IGNORECASE)

# Low-latency input: no probe buffering, TCP interleaved (MediaMTX config allows TCP only).
DEFAULT_OPTIONS = {
    "rtsp_transport": "tcp",
    "fflags": "nobuffer",
    "flags": "low_delay",
    "analyzeduration": "1000000",
    "probesize": "500000",
}


def redact_url(url: str) -> str:
    """``rtsp://user:pass@host/...`` → ``rtsp://***@host/...`` (for logs)."""
    return _CREDENTIALS.sub(r"\1***@", url)


def _default_opener(url, options, timeout):
    import av

    return av.open(url, options=options, timeout=timeout)


def _to_bgr(frame):
    """PyAV VideoFrame → BGR ndarray; anything else (tests) is returned as is."""
    to_ndarray = getattr(frame, "to_ndarray", None)
    if to_ndarray is None:
        return frame
    return to_ndarray(format="bgr24")


class RtspFrameSource(FrameSource):
    def __init__(self, camera_id: str, url: str, *,
                 open_timeout: float = 10.0, read_timeout: float = 5.0,
                 backoff_initial: float = 0.5, backoff_max: float = 10.0,
                 max_drift: float = 2.0,
                 options: Optional[dict] = None,
                 opener: Callable = _default_opener,
                 clock: Callable[[], float] = time.time):
        self.camera_id = camera_id
        self.url = url
        self.open_timeout = open_timeout
        self.read_timeout = read_timeout
        self.backoff_initial = backoff_initial
        self.backoff_max = backoff_max
        self.max_drift = max_drift
        self.options = dict(DEFAULT_OPTIONS if options is None else options)
        self._opener = opener
        self._clock = clock

        self._cond = threading.Condition()
        self._latest = None          # (frame, ts)
        self._seq = 0                # frames decoded
        self._taken = 0              # _seq of the last frame read()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name=f"rtsp-{camera_id[:8]}", daemon=True)
        self.connected = False
        self.connections = 0         # successful connections (delivered at least one frame)
        self.failures = 0            # failed / ended connections

    # ---------------------------------------------------------------- FrameSource
    def start(self) -> None:
        if not self._thread.is_alive() and not self._stop.is_set():
            self._thread.start()

    def read(self, timeout: float, latest: bool = True) -> Optional[SourceFrame]:
        deadline = time.monotonic() + timeout
        with self._cond:
            while self._seq == self._taken and not self._stop.is_set():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._cond.wait(remaining)
            if self._stop.is_set() or self._latest is None:
                return None
            skipped = self._seq - self._taken - 1
            self._taken = self._seq
            frame, ts = self._latest
        if skipped > 0:
            FRAMES_DROPPED.labels(self.camera_id, "source_replaced").inc(skipped)
        picked_at = time.monotonic()
        with stage_timer("decode"):   # colour conversion only; the H.264 decode runs on the reader thread
            try:
                bgr = _to_bgr(frame)
            except Exception as e:  # corrupt frame
                logger.warning("Camera %s: frame conversion failed: %s", self.camera_id, e)
                FRAMES_DROPPED.labels(self.camera_id, "decode").inc()
                return None
        return SourceFrame(bgr, ts, picked_at)

    def clear(self, stage: str = "idle") -> int:
        with self._cond:
            pending = self._seq - self._taken
            self._taken = self._seq
        if pending:
            FRAMES_DROPPED.labels(self.camera_id, stage).inc(pending)
        return pending

    def close(self) -> None:
        self._stop.set()
        with self._cond:
            self._cond.notify_all()

    def join(self, timeout: float = 5.0) -> bool:
        if self._thread.is_alive() and self._thread is not threading.current_thread():
            self._thread.join(timeout)
        return not self._thread.is_alive()

    # ---------------------------------------------------------------- reader thread
    def _run(self) -> None:
        backoff = self.backoff_initial
        first_attempt = True
        while not self._stop.is_set():
            if not first_attempt:
                RTSP_RECONNECTS.labels(self.camera_id).inc()
            first_attempt = False
            delivered = False
            try:
                delivered = self._read_connection()
                if not self._stop.is_set():
                    logger.info("Camera %s: RTSP stream ended, reconnecting", self.camera_id)
            except Exception as e:
                if not self._stop.is_set():
                    # The exception text may contain the URL: redact the credentials.
                    logger.warning("Camera %s: RTSP %s: %s", self.camera_id, redact_url(self.url),
                                   redact_url(f"{type(e).__name__}: {e}")[:300])
            finally:
                if self.connected:
                    self.connected = False
            if self._stop.is_set():
                break
            self.failures += 1
            if delivered:
                backoff = self.backoff_initial
            self._stop.wait(backoff)
            backoff = min(backoff * 2, self.backoff_max)

    def _read_connection(self) -> bool:
        """Open, decode until the stream ends / fails / stop. Returns True if any frame arrived."""
        container = self._opener(self.url, self.options, (self.open_timeout, self.read_timeout))
        delivered = False
        anchor = None
        try:
            stream = container.streams.video[0]
            for packet in container.demux(stream):
                if self._stop.is_set():
                    break
                for frame in packet.decode():
                    if self._stop.is_set():
                        break
                    now = self._clock()
                    pts = getattr(frame, "time", None)
                    if pts is None:
                        ts = now
                    else:
                        offset = now - pts
                        if anchor is None or offset < anchor or offset - anchor > self.max_drift:
                            anchor = offset
                        ts = anchor + pts
                    if not delivered:
                        delivered = True
                        self.connected = True
                        self.connections += 1
                        logger.info("Camera %s: RTSP connected (%s)", self.camera_id, redact_url(self.url))
                    FRAMES_RECEIVED.labels(self.camera_id).inc()
                    with self._cond:
                        self._latest = (frame, ts)
                        self._seq += 1
                        self._cond.notify_all()
        finally:
            try:
                container.close()
            except Exception:
                pass
        return delivered
