"""Process-wide person detector shared by every camera: one model, one scheduler thread, batching.

Each camera's worker calls ``submit(camera_id, frame, ts)`` and gets a ``concurrent.futures.Future``
that resolves to an ``InferenceResult``. The scheduler thread collects pending requests and runs them
through the detector in batches:

* **latest-only**: a camera has at most one pending request. Submitting again before the scheduler
  picked the previous one replaces its frame; the older future is cancelled.
* **batching**: a batch holds at most ``min(batch_size, detector.max_batch)`` requests. Once the
  first request is pending the scheduler waits until the batch is full or ``max_wait_ms`` elapsed
  since that request was submitted, whichever comes first. With ``max_batch == 1`` (``best.onnx`` is
  exported with a fixed batch of 1) it never waits: requests run one by one, round-robin, on the
  single shared session.
* **fairness**: requests are served in the order their camera started waiting (a replacement keeps
  its place in line), so with N cameras every camera is served within ``ceil(N / batch)`` batches.
* **errors**: an exception raised by the detector is set on every future of that batch.
* **shutdown**: ``stop()`` cancels every pending future; ``cancel(camera_id)`` drops one camera's
  pending request (recorder stopped / evicted).

Nothing here depends on FastAPI: the engine can run inside a standalone worker process (P2-2).
The model loads lazily (``warmup()`` or first request), so importing the app and TestClient tests
never touch ONNX; tests inject a fake detector or engine (``set_inference_engine``).
"""

from __future__ import annotations

import logging
import threading
import time
from collections import OrderedDict
from concurrent.futures import Future
from dataclasses import dataclass
from typing import Callable, Optional, Protocol

import numpy as np

from app.core.metrics import (
    INFERENCE_BATCH_SIZE, INFERENCE_PENDING, INFERENCE_REPLACED, INFERENCE_WAIT_SECONDS, stage_timer,
)

logger = logging.getLogger(__name__)


class Detector(Protocol):
    """What the engine needs from a detector backend."""

    max_batch: int

    def detect_batch(self, frames: list[np.ndarray]) -> list[list[dict]]:
        """One list of ``{"bbox": (x1, y1, x2, y2), "conf", "cls"}`` per frame, same order."""
        ...


class EngineClosed(RuntimeError):
    """The engine was stopped; the request was not run."""


@dataclass(frozen=True, slots=True)
class InferenceResult:
    camera_id: str
    ts: float  # the caller's timestamp, passed through
    detections: list
    batch_size: int  # size of the batch this frame ran in
    wait_seconds: float  # submit -> batch start


@dataclass(slots=True)
class _Request:
    camera_id: str
    frame: np.ndarray
    ts: float
    submitted: float  # monotonic, time of the first unserved submit of this camera
    future: Future


SUPPORTED_BACKENDS = ("ultralytics-onnx", "onnxruntime", "openvino", "tflite")


def create_detector(backend: str, model_path: str, batch_size: int = 1, threads: int = 0) -> Detector:
    """Build a detector backend (P3-1). ``threads``: intra-op threads, 0 = the runtime's default.

    * ``ultralytics-onnx``: ``ultralytics.YOLO`` over ONNX Runtime (the P1-5 default).
    * ``onnxruntime``: the same model on a bare ONNX Runtime session (shared letterbox + NMS).
    * ``openvino``: OpenVINO CPU; ``model_path`` may be an ONNX file or an IR ``.xml`` (INT8).
    * ``tflite``: TFLite/LiteRT float32 or INT8, batch 1 (edge reference).
    """
    if backend == "ultralytics-onnx":
        from app.ai.detectors.yolo_detector import Yolo_Detect

        return Yolo_Detect(str(model_path), batch_size=batch_size, warmup=True)
    if backend == "onnxruntime":
        from app.ai.detectors.runtimes import OrtDetector

        return OrtDetector(model_path, batch_size=batch_size, threads=threads, warmup=True)
    if backend == "openvino":
        from app.ai.detectors.runtimes import OpenVinoDetector

        return OpenVinoDetector(model_path, batch_size=batch_size, threads=threads, warmup=True)
    if backend == "tflite":
        from app.ai.detectors.runtimes import TfliteDetector

        return TfliteDetector(model_path, batch_size=batch_size, threads=threads, warmup=True)
    raise ValueError(f"unknown detector backend {backend!r} (supported: {', '.join(SUPPORTED_BACKENDS)})")


class InferenceEngine:
    def __init__(
        self,
        detector_factory: Callable[[], Detector],
        *,
        batch_size: int = 4,
        max_wait_ms: float = 10.0,
        name: str = "yolo",
        clock: Callable[[], float] = time.monotonic,
    ):
        self._factory = detector_factory
        self.batch_size = max(1, int(batch_size))
        self.max_wait = max(0.0, float(max_wait_ms)) / 1000.0
        self.name = name
        self._clock = clock

        self._detector: Optional[Detector] = None
        self._load_lock = threading.Lock()
        self.load_count = 0  # how many times the model was loaded (must stay <= 1)

        self._cond = threading.Condition()
        self._pending: "OrderedDict[str, _Request]" = OrderedDict()
        self._thread: Optional[threading.Thread] = None
        self._closed = False
        INFERENCE_PENDING.set_function(self.pending_count)

    # ---------------------------------------------------------------- model
    @property
    def loaded(self) -> bool:
        return self._detector is not None

    @property
    def detector(self) -> Detector:
        if self._detector is None:
            with self._load_lock:
                if self._detector is None:
                    started = time.perf_counter()
                    detector = self._factory()
                    self.load_count += 1
                    self._detector = detector
                    logger.info(
                        "Inference engine %s: detector loaded in %.1f s, shared by all cameras "
                        "(max_batch=%d, batch_size=%d, max_wait_ms=%.0f, load #%d)",
                        self.name, time.perf_counter() - started, self.max_batch_of(detector),
                        self.batch_size, self.max_wait * 1000, self.load_count,
                    )
        return self._detector

    @staticmethod
    def max_batch_of(detector) -> int:
        return max(1, int(getattr(detector, "max_batch", 1) or 1))

    @property
    def effective_batch(self) -> int:
        return min(self.batch_size, self.max_batch_of(self.detector))

    def warmup(self) -> None:
        """Load the model now (blocking) instead of on the first request."""
        _ = self.detector

    def pending_count(self) -> int:
        return len(self._pending)

    # ---------------------------------------------------------------- lifecycle
    def start(self) -> None:
        """Start the scheduler thread (idempotent; ``submit`` calls it). Re-opens a stopped engine."""
        with self._cond:
            self._closed = False
            self._ensure_thread_locked()

    def _ensure_thread_locked(self) -> None:
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._loop, name=f"inference-{self.name}", daemon=True)
            self._thread.start()

    def _exiting_locked(self) -> bool:
        """True for a scheduler thread that must exit: engine stopped, or replaced by a newer thread
        after a stop()/start() (only one thread ever runs the detector)."""
        return self._closed or self._thread is not threading.current_thread()

    def stop(self, timeout: float = 5.0) -> bool:
        """Cancel every pending request and stop the scheduler. A batch already running finishes and
        resolves its futures. Returns True if the thread exited within ``timeout``."""
        with self._cond:
            self._closed = True
            pending = list(self._pending.values())
            self._pending.clear()
            thread, self._thread = self._thread, None
            self._cond.notify_all()
        for req in pending:
            req.future.cancel()
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout)
            if thread.is_alive():
                logger.warning("Inference engine %s: scheduler still running after %.1f s", self.name, timeout)
                return False
        return True

    # ---------------------------------------------------------------- producer side
    def submit(self, camera_id: str, frame: np.ndarray, ts: Optional[float] = None) -> Future:
        """Queue ``frame`` for detection; never blocks. Replaces this camera's unserved request.

        The future resolves to an ``InferenceResult``; it is cancelled if replaced, dropped by
        ``cancel`` / ``stop``, and carries ``EngineClosed`` if the engine is stopped.
        """
        fut: Future = Future()
        replaced = None
        with self._cond:
            if self._closed:
                fut.set_exception(EngineClosed(f"inference engine {self.name} is stopped"))
                return fut
            self._ensure_thread_locked()
            ts = time.time() if ts is None else ts
            old = self._pending.get(camera_id)
            if old is not None:
                # Keep its place in line (fairness): only the frame and future change.
                replaced = old.future
                self._pending[camera_id] = _Request(camera_id, frame, ts, old.submitted, fut)
            else:
                self._pending[camera_id] = _Request(camera_id, frame, ts, self._clock(), fut)
            self._cond.notify_all()
        if replaced is not None:
            replaced.cancel()
            INFERENCE_REPLACED.labels(camera_id).inc()
        return fut

    def cancel(self, camera_id: str) -> bool:
        """Drop the camera's unserved request (its future is cancelled). True if there was one."""
        with self._cond:
            req = self._pending.pop(camera_id, None)
        if req is None:
            return False
        req.future.cancel()
        return True

    def detect(self, camera_id: str, frame: np.ndarray, ts: Optional[float] = None,
               timeout: Optional[float] = None) -> InferenceResult:
        """Blocking convenience: ``submit(...).result(timeout)``."""
        return self.submit(camera_id, frame, ts).result(timeout)

    # ---------------------------------------------------------------- scheduler
    def _take_batch(self) -> Optional[list[_Request]]:
        """Wait for work and return the next batch (None when stopped)."""
        with self._cond:
            while not self._pending and not self._exiting_locked():
                self._cond.wait()
            if self._exiting_locked():
                return None
        # Load outside the condition lock: submit() must never wait for the model.
        try:
            limit = self.effective_batch
        except Exception as exc:
            logger.exception("Inference engine %s: loading the detector failed", self.name)
            self._fail_pending(exc)
            with self._cond:  # don't spin if loading keeps failing (stop() wakes us up)
                if not self._exiting_locked():
                    self._cond.wait(1.0)
            return []
        with self._cond:
            if limit > 1:
                while self._pending and len(self._pending) < limit and not self._exiting_locked():
                    oldest = next(iter(self._pending.values()))
                    remaining = oldest.submitted + self.max_wait - self._clock()
                    if remaining <= 0:
                        break
                    self._cond.wait(remaining)
            if self._exiting_locked():
                return None
            batch = []
            while self._pending and len(batch) < limit:
                _, req = self._pending.popitem(last=False)
                if req.future.set_running_or_notify_cancel():  # False: cancelled by the caller
                    batch.append(req)
            return batch

    def _fail_pending(self, exc: BaseException) -> None:
        with self._cond:
            pending = list(self._pending.values())
            self._pending.clear()
        for req in pending:
            if req.future.set_running_or_notify_cancel():
                req.future.set_exception(exc)

    def _run(self, batch: list[_Request]) -> None:
        started = self._clock()
        INFERENCE_BATCH_SIZE.observe(len(batch))
        waits = [max(0.0, started - r.submitted) for r in batch]
        for w in waits:
            INFERENCE_WAIT_SECONDS.observe(w)
        try:
            with stage_timer("detect"):
                outputs = self.detector.detect_batch([r.frame for r in batch])
            if len(outputs) != len(batch):
                raise RuntimeError(f"detector returned {len(outputs)} results for {len(batch)} frames")
        except BaseException as exc:  # every caller of this batch gets the error
            for r in batch:
                r.future.set_exception(exc)
            if not isinstance(exc, Exception):
                raise
            logger.warning("Inference engine %s: batch of %d failed: %r", self.name, len(batch), exc)
            return
        for r, dets, w in zip(batch, outputs, waits):
            r.future.set_result(InferenceResult(r.camera_id, r.ts, dets, len(batch), w))

    def _loop(self) -> None:
        while True:
            batch = self._take_batch()
            if batch is None:
                return
            if batch:
                self._run(batch)


# ======================================================================
# Process-wide instance
# ======================================================================
_engine: Optional[InferenceEngine] = None
_engine_lock = threading.Lock()


def build_inference_engine(settings=None) -> InferenceEngine:
    """An engine configured from settings (model still lazy)."""
    if settings is None:
        from app.core.config import settings

    backend, path, batch = settings.detector_backend, settings.yolo_model_path, settings.inference_batch_size
    threads = settings.detector_threads
    return InferenceEngine(
        lambda: create_detector(backend, path, batch, threads),
        batch_size=batch,
        max_wait_ms=settings.inference_max_wait_ms,
        name=backend,
    )


def get_inference_engine() -> InferenceEngine:
    """The process-wide engine (created on first call, model loaded lazily)."""
    global _engine
    if _engine is None:
        with _engine_lock:
            if _engine is None:
                _engine = build_inference_engine()
    return _engine


def set_inference_engine(engine: Optional[InferenceEngine]) -> None:
    """Replace the process-wide engine (tests). ``None`` resets to a fresh lazy default."""
    global _engine
    with _engine_lock:
        _engine = engine
