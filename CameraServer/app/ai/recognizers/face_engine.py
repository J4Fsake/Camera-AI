"""Process-wide face models (RetinaFace detector + ArcFace embedder), loaded once and shared.

Every consumer (the async ``FaceWorker`` of all cameras and ``FaceEmbeddingService`` for uploads)
uses the same ``FaceEngine`` from ``get_face_engine()``, so a process holds exactly one set of face
models. The models load lazily on first use: importing the app or running TestClient tests never
touches ONNX. Tests inject a fake with ``set_face_engine()``.

Thread safety: ``onnxruntime.InferenceSession.run`` may be called concurrently from several threads
on one session (documented ORT guarantee). uniface 1.5.3 keeps no per-call state on the model
objects: ``RetinaFace`` with a static ``input_size`` precomputes its anchors in ``__init__`` and
``ArcFace.get_embedding`` only aligns, preprocesses and calls ``session.run``. So inference needs no
lock; only the one-time lazy load is guarded.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from typing import Callable, Optional

import numpy as np

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class DetectedFace:
    """The largest face found in an image, in that image's pixel coordinates."""

    bbox: tuple[float, float, float, float]
    landmarks: np.ndarray  # (5, 2)
    score: float

    @property
    def width(self) -> float:
        return self.bbox[2] - self.bbox[0]

    @property
    def height(self) -> float:
        return self.bbox[3] - self.bbox[1]


def _ort_threads() -> int:
    from app.core.config import settings

    return settings.face_ort_threads


def _limit_threads(model, threads: int):
    """Rebuild a uniface model's ORT session with ``threads`` intra-op threads and no spin-waiting.

    The face models run on FaceWorker threads *concurrently* with YOLO. With ORT defaults each
    session spins one thread per physical core, so the two fight for every core and YOLO latency
    rises. ``threads <= 0`` keeps uniface's default session.
    """
    path = getattr(model, "_model_path", None) or getattr(model, "model_path", None)
    if threads <= 0 or not path:
        return model
    import onnxruntime as ort

    opts = ort.SessionOptions()
    opts.intra_op_num_threads = threads
    opts.inter_op_num_threads = 1
    opts.add_session_config_entry("session.intra_op.allow_spinning", "0")
    opts.log_severity_level = 3
    model.session = ort.InferenceSession(str(path), sess_options=opts, providers=model.session.get_providers())
    return model


def _default_detector():
    from uniface import RetinaFace

    return _limit_threads(RetinaFace(), _ort_threads())


def _default_embedder():
    from uniface import ArcFace

    return _limit_threads(ArcFace(), _ort_threads())


class FaceEngine:
    """RetinaFace + ArcFace behind a lazy, thread-safe load."""

    def __init__(
        self,
        detector_factory: Callable[[], object] = _default_detector,
        embedder_factory: Callable[[], object] = _default_embedder,
    ):
        self._detector_factory = detector_factory
        self._embedder_factory = embedder_factory
        self._detector = None
        self._embedder = None
        self._load_lock = threading.Lock()
        self.load_count = 0  # how many times the model set was loaded (must stay <= 1)

    @property
    def loaded(self) -> bool:
        return self._detector is not None

    def _ensure_loaded(self) -> None:
        if self._detector is not None:
            return
        with self._load_lock:
            if self._detector is not None:
                return
            detector = self._detector_factory()
            embedder = self._embedder_factory()
            self._embedder = embedder
            self._detector = detector  # published last: `loaded` implies both are set
            self.load_count += 1
            logger.info("Face models loaded (RetinaFace + ArcFace), shared process-wide (load #%d)",
                        self.load_count)

    def warmup(self) -> None:
        """Load the models now instead of on first use."""
        self._ensure_loaded()

    def detect_largest(self, image: np.ndarray) -> Optional[DetectedFace]:
        """Largest face in ``image`` (BGR), or None."""
        if image is None or image.size == 0:
            return None
        self._ensure_loaded()
        faces = self._detector.detect(image)
        if not faces:
            return None
        face = max(faces, key=lambda f: (f["bbox"][2] - f["bbox"][0]) * (f["bbox"][3] - f["bbox"][1]))
        x1, y1, x2, y2 = (float(v) for v in face["bbox"][:4])
        return DetectedFace(
            bbox=(x1, y1, x2, y2),
            landmarks=np.asarray(face["landmarks"]),
            score=float(face.get("confidence", 1.0)),
        )

    def embed(self, image: np.ndarray, landmarks: np.ndarray) -> np.ndarray:
        """L2-normalized ArcFace embedding, shape ``(D,)`` float32."""
        self._ensure_loaded()
        emb = np.asarray(self._embedder.get_normalized_embedding(image, landmarks), dtype=np.float32)
        return emb.reshape(-1)


_engine: Optional[FaceEngine] = None
_engine_lock = threading.Lock()


def get_face_engine() -> FaceEngine:
    """The process-wide engine (created on first call, models still lazy)."""
    global _engine
    if _engine is None:
        with _engine_lock:
            if _engine is None:
                _engine = FaceEngine()
    return _engine


def set_face_engine(engine: Optional[FaceEngine]) -> None:
    """Replace the process-wide engine (tests). ``None`` resets to a fresh lazy default."""
    global _engine
    with _engine_lock:
        _engine = engine
