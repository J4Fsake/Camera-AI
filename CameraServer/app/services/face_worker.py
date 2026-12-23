"""Asynchronous face recognition: a small thread pool behind a bounded queue, plus per-track voting.

The camera pipeline never waits for face recognition. On a detection frame ``StreamRecorder`` copies
the crop of each eligible track and calls ``FaceWorker.submit`` (non-blocking ``put_nowait``; when the
queue is full the job is dropped and counted in ``face_dropped_total``). A worker thread runs
RetinaFace + ArcFace from the shared ``FaceEngine``, matches the embedding against the gallery that
was current at submit time and hands a ``FaceResult`` to the job's callback, which updates the
recorder's per-track ``TrackIdentity`` under the recorder's face lock.

``IdentityPolicy`` decides when a track is (re)submitted and when an identity is confirmed: a name
is accepted once at least 2 of the last 3 face results agree on it with score >= threshold.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import Counter as _Counter, deque
from dataclasses import dataclass, field
from queue import Empty, Full, Queue
from typing import Callable, Optional

import numpy as np

from app.ai.recognizers import face_quality
from app.ai.recognizers.face_engine import FaceEngine, get_face_engine
from app.ai.recognizers.face_gallery import FaceGallery
from app.core.metrics import FACE_DROPPED, FACE_QUEUE_DEPTH, stage_timer

logger = logging.getLogger(__name__)

UNKNOWN = "Unknown"
# Shown while votes are being collected. cv2.putText (Hershey fonts) only renders ASCII, so this is
# the English stand-in for "Đang nhận diện…".
PENDING_LABEL = "Recognizing..."


# ======================================================================
# Jobs / results
# ======================================================================
@dataclass(frozen=True, slots=True)
class FaceResult:
    """Outcome of one recognition attempt.

    ``status``: ``match`` (name >= threshold), ``unknown`` (a face, no gallery person >= threshold),
    ``no_face`` (no face, or rejected by the quality filter), ``error`` (exception in the models).
    Only ``match`` / ``unknown`` count as votes.
    """

    status: str
    name: Optional[str] = None
    score: float = 0.0

    @property
    def is_vote(self) -> bool:
        return self.status in ("match", "unknown")


@dataclass(slots=True)
class FaceJob:
    camera_id: str
    track_id: int
    crop: np.ndarray  # owned copy, never a view into a frame that is drawn on afterwards
    ts: float
    gallery: FaceGallery  # gallery current at submit time
    on_result: Callable[["FaceJob", FaceResult], None]
    token: object = None  # opaque for the worker; the recorder uses it to discard stale results


# ======================================================================
# Worker pool
# ======================================================================
class FaceWorker:
    """Process-wide face recognition pool shared by every camera."""

    def __init__(
        self,
        engine: Optional[FaceEngine] = None,
        *,
        workers: int = 1,
        queue_size: int = 8,
        threshold: float = 0.5,
        min_face_px: int = 0,
        min_det_score: float = 0.0,
        min_sharpness: float = 0.0,
        max_yaw: float = float("inf"),
        gallery_strategy: str = "max",
    ):
        self._engine = engine
        self.workers = max(1, int(workers))
        self.threshold = threshold
        self.min_face_px = min_face_px
        self.min_det_score = min_det_score
        self.min_sharpness = min_sharpness  # Laplacian variance of the face box; 0 = off
        self.max_yaw = max_yaw  # nose offset / eye distance (face_quality.yaw_ratio); inf = off
        self.gallery_strategy = gallery_strategy  # FaceGallery.person_scores strategy: max | mean | top2
        self._queue: Queue = Queue(maxsize=max(1, int(queue_size)))
        self._threads: list[threading.Thread] = []
        self._start_lock = threading.Lock()
        self._running = False
        self._closed = False  # set by stop(): submit() then drops instead of restarting the threads
        FACE_QUEUE_DEPTH.set_function(self._queue.qsize)

    @property
    def engine(self) -> FaceEngine:
        return self._engine or get_face_engine()

    def qsize(self) -> int:
        return self._queue.qsize()

    # ---------------------------------------------------------------- lifecycle
    def start(self) -> None:
        """Start the threads (idempotent; ``submit`` calls it lazily). Re-opens a stopped worker."""
        if self._running:
            return
        with self._start_lock:
            if self._running:
                return
            self._closed = False
            self._running = True
            self._threads = [
                threading.Thread(target=self._loop, name=f"face-worker-{i}", daemon=True)
                for i in range(self.workers)
            ]
            for t in self._threads:
                t.start()

    def stop(self, timeout: float = 2.0) -> None:
        """Stop the threads; queued jobs are discarded without calling their callbacks."""
        with self._start_lock:
            self._closed = True
            if not self._running:
                return
            self._running = False
            threads, self._threads = self._threads, []
        while True:  # drop pending jobs so the sentinels fit
            try:
                self._queue.get_nowait()
            except Empty:
                break
        for _ in threads:
            try:
                self._queue.put(None, timeout=timeout)
            except Full:
                break
        deadline = time.monotonic() + timeout
        for t in threads:
            t.join(max(0.0, deadline - time.monotonic()))

    # ---------------------------------------------------------------- producer side
    def submit(self, job: FaceJob) -> bool:
        """Queue a job without ever blocking. False (and ``face_dropped_total`` +1) when full or stopped."""
        if self._closed:
            FACE_DROPPED.labels(job.camera_id).inc()
            return False
        self.start()
        try:
            self._queue.put_nowait(job)
            return True
        except Full:
            FACE_DROPPED.labels(job.camera_id).inc()
            return False

    # ---------------------------------------------------------------- consumer side
    def _loop(self) -> None:
        while self._running:
            try:
                job = self._queue.get(timeout=0.5)
            except Empty:
                continue
            if job is None:
                break
            result = self.process(job)
            if not self._running:
                break
            try:
                job.on_result(job, result)
            except Exception:
                logger.exception("Face result callback failed (camera %s)", job.camera_id)

    def _good_quality(self, crop: np.ndarray, face) -> bool:
        """Blur / pose gate (P3-2): a rejected crop is a missing vote, never an "Unknown" one."""
        if self.min_sharpness > 0 and face_quality.sharpness(crop, face.bbox) < self.min_sharpness:
            return False
        return not (self.max_yaw != float("inf") and face_quality.yaw_ratio(face.landmarks) > self.max_yaw)

    def process(self, job: FaceJob) -> FaceResult:
        """Detect the largest face in the crop, embed it and match it (runs on a worker thread)."""
        try:
            with stage_timer("face"):
                engine = self.engine
                face = engine.detect_largest(job.crop)
                if face is None:
                    return FaceResult("no_face")
                if face.score < self.min_det_score or min(face.width, face.height) < self.min_face_px:
                    return FaceResult("no_face")
                if not self._good_quality(job.crop, face):
                    return FaceResult("no_face")
                emb = engine.embed(job.crop, face.landmarks)
                match = job.gallery.match(emb, self.gallery_strategy)
        except Exception:
            logger.exception("Face recognition failed (camera %s, track %s)", job.camera_id, job.track_id)
            return FaceResult("error")
        if match is None or match.score < self.threshold:
            return FaceResult("unknown", None, 0.0 if match is None else round(match.score, 3))
        return FaceResult("match", match.name, round(match.score, 3))


# ======================================================================
# Per-track identity + voting policy
# ======================================================================
@dataclass(slots=True)
class TrackIdentity:
    """Face state of one track. Owned by the recorder, guarded by its face lock."""

    last_seen: float = 0.0
    votes: deque = field(default_factory=lambda: deque(maxlen=IdentityPolicy.VOTE_WINDOW))
    attempts: int = 0
    pending_since: Optional[float] = None
    last_result_ts: float = 0.0
    last_result_found_face: bool = False
    confirmed: Optional[dict] = None  # {"name", "score"} once 2 of the last 3 votes agree


class IdentityPolicy:
    """When to (re)try a track and when its identity is confirmed."""

    VOTE_WINDOW = 3
    VOTES_NEEDED = 2

    def __init__(self, max_attempts: int = 10, retry_interval: float = 2.0, pending_timeout: float = 5.0):
        self.max_attempts = max(1, int(max_attempts))
        self.retry_interval = retry_interval
        self.pending_timeout = pending_timeout

    def should_submit(self, st: TrackIdentity, now: float) -> bool:
        if st.confirmed is not None or st.attempts >= self.max_attempts:
            return False
        if st.pending_since is not None:
            if now - st.pending_since < self.pending_timeout:
                return False
            st.pending_since = None  # result lost (should not happen): allow a new attempt
        if st.attempts == 0:
            return True
        # Burst until the first vote window is full while faces are visible; otherwise back off.
        burst = st.last_result_found_face and len(st.votes) < self.VOTE_WINDOW
        return burst or now - st.last_result_ts >= self.retry_interval

    def mark_submitted(self, st: TrackIdentity, now: float) -> None:
        st.pending_since = now
        st.attempts += 1

    def mark_dropped(self, st: TrackIdentity) -> None:
        """The queue was full: the attempt did not happen."""
        st.pending_since = None
        st.attempts = max(0, st.attempts - 1)

    def add_result(self, st: TrackIdentity, result: FaceResult, now: float) -> None:
        st.pending_since = None
        st.last_result_ts = now
        st.last_result_found_face = result.is_vote
        if not result.is_vote or st.confirmed is not None:
            return
        st.votes.append((result.name if result.status == "match" else None, result.score))
        st.confirmed = self.confirmed_identity(st.votes)

    @classmethod
    def confirmed_identity(cls, votes) -> Optional[dict]:
        """``{"name", "score"}`` if >= 2 of the last 3 votes name the same person, else None."""
        recent = list(votes)[-cls.VOTE_WINDOW:]
        counts = _Counter(name for name, _ in recent if name is not None)
        if not counts:
            return None
        name, n = counts.most_common(1)[0]
        if n < cls.VOTES_NEEDED:
            return None
        score = max(s for v, s in recent if v == name)
        return {"name": name, "score": score}

    def identity(self, st: Optional[TrackIdentity]) -> dict:
        """Identity for events: the confirmed one, else Unknown."""
        if st is not None and st.confirmed is not None:
            return dict(st.confirmed)
        return {"name": UNKNOWN, "score": 0.0}

    def label(self, st: Optional[TrackIdentity]) -> str:
        """Text drawn on the box."""
        if st is None:
            return PENDING_LABEL
        if st.confirmed is not None:
            return st.confirmed["name"]
        exhausted = st.attempts >= self.max_attempts and st.pending_since is None
        if len(st.votes) >= self.VOTE_WINDOW or exhausted:
            return UNKNOWN
        return PENDING_LABEL


# ======================================================================
# Process-wide instance
# ======================================================================
_worker: Optional[FaceWorker] = None
_worker_lock = threading.Lock()


def get_face_worker() -> FaceWorker:
    """The process-wide worker, configured from settings (threads start on first submit)."""
    global _worker
    if _worker is None:
        with _worker_lock:
            if _worker is None:
                from app.core.config import settings

                _worker = FaceWorker(
                    workers=settings.face_workers,
                    queue_size=settings.face_queue_size,
                    threshold=settings.face_threshold,
                    min_face_px=settings.face_min_face_px,
                    min_det_score=settings.face_min_det_score,
                    min_sharpness=settings.face_min_sharpness,
                    max_yaw=settings.face_max_yaw,
                    gallery_strategy=settings.face_gallery_strategy,
                )
    return _worker
