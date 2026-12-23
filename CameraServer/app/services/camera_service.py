"""Owns the per-camera ``StreamRecorder`` objects and their lifecycle.

* Only the camera websocket (ingest) creates recorders (``get_or_create``). REST routes use ``get`` and
  only touch a recorder that already exists; otherwise they update the DB / caches, which a recorder
  reads when it is created. So toggling AI or editing zones of an offline camera loads no model.
* One ingest connection per camera (``connect``): a new connection **replaces** the old one. A camera
  that reconnects after a network glitch usually does so before the server notices that the old TCP
  connection is dead (half-open sockets can linger for minutes), so "reject the newcomer" would lock the
  real camera out until then. The newcomer already proved it holds the camera's device token.
* A watchdog thread (``tick`` every ``tick_seconds``) moves silent ACTIVE recorders to IDLE (segment
  finalized), evicts recorders IDLE for ``evict_after`` with no camera attached, and mirrors the online
  state (ACTIVE) into ``cameras.is_online``, off the event loop.
* ``stop_all`` (lifespan shutdown) stops every recorder, so every open segment gets finalized.
"""

import logging
import threading
import time
from typing import Callable, Dict, Optional

from app.core.config import settings
from app.services.recorder_lifecycle import RecorderState
# Imported eagerly (at server start): importing the model libraries holds the GIL for seconds, which
# would freeze the event loop if it first happened while a camera connects.
from app.services.streamming_service import StreamRecorder

logger = logging.getLogger(__name__)


class CameraNotFound(Exception):
    """The camera id does not exist in the ``cameras`` table."""


class ManagerClosed(RuntimeError):
    """The server is shutting down; no new recorders."""


def _default_online_writer(camera_id: str, online: bool) -> None:
    from app.database.repositories.camera_repository import CameraRepository

    CameraRepository.set_online(camera_id, online)


class CameraManager:
    def __init__(self, zone_service, face_recognition_service, face_worker=None, *,
                 inference_engine=None,
                 recorder_factory: Optional[Callable] = None,
                 idle_timeout: Optional[float] = None,
                 evict_after: Optional[float] = None,
                 online_writer: Optional[Callable[[str, bool], None]] = _default_online_writer,
                 clock: Callable[[], float] = time.monotonic,
                 tick_seconds: float = 1.0,
                 join_timeout: float = 5.0):
        self.recorders: Dict = {}
        self.lock = threading.Lock()
        self.zone_service = zone_service
        self.face_recognition_service = face_recognition_service
        self.face_worker = face_worker  # None = process-wide default (services/face_worker.py)
        self.inference_engine = inference_engine  # None = process-wide default (ai/inference_engine.py)
        self._factory = recorder_factory or self._build_recorder
        self.idle_timeout = float(idle_timeout if idle_timeout is not None else settings.recorder_idle_timeout_seconds)
        self.evict_after = float(evict_after if evict_after is not None else settings.recorder_evict_after_seconds)
        self._online_writer = online_writer
        self._clock = clock
        self._tick_seconds = tick_seconds
        self._join_timeout = join_timeout

        self._create_locks: Dict[str, threading.Lock] = {}
        self._ingest: Dict[str, object] = {}       # camera_id -> current ingest session
        self._published: set = set()              # cameras this process wrote is_online=true for
        self._closed = False
        self._stop_event = threading.Event()
        self._watchdog: Optional[threading.Thread] = None

    # ------------------------------------------------------------------ creation / lookup
    def _build_recorder(self, camera_id: str):
        r = StreamRecorder(camera_id, clock=self._clock, face_worker=self.face_worker,
                           inference_engine=self.inference_engine)
        try:
            r.zone_service = self.zone_service
            r.face_recognition_service = self.face_recognition_service
            r.load_zones()
            r.update_zones()
            r.load_embeddings()
            r.update_embeddings()
        except Exception:
            r.stop(timeout=self._join_timeout)
            r.detach_metrics()
            raise
        return r

    def get(self, camera_id: str):
        """The running recorder of ``camera_id`` or None. Never creates one (REST routes)."""
        with self.lock:
            return self.recorders.get(camera_id)

    def get_or_create(self, camera_id: str):
        """Return the recorder, creating it if needed (camera ingest only).

        Blocking (Supabase queries + model loading): call it from a worker thread, never on the event
        loop. Creations of different cameras run in parallel; concurrent calls for the same camera wait
        for the first one. Raises ``CameraNotFound`` / ``ManagerClosed``.
        """
        with self.lock:
            if self._closed:
                raise ManagerClosed("server is shutting down")
            r = self.recorders.get(camera_id)
            if r is not None:
                return r
            create_lock = self._create_locks.setdefault(camera_id, threading.Lock())

        with create_lock:
            with self.lock:
                r = self.recorders.get(camera_id)
                if r is not None:
                    return r
            r = self._factory(camera_id)  # slow, outside the manager lock
            with self.lock:
                self._create_locks.pop(camera_id, None)
                if not self._closed:
                    self.recorders[camera_id] = r
                    logger.info("Camera %s: recorder created", camera_id)
                    return r
            # stop_all() ran while the models were loading
            r.stop(timeout=self._join_timeout)
            r.detach_metrics()
            raise ManagerClosed("server is shutting down")

    def all_camera_ids(self):
        with self.lock:
            return list(self.recorders.keys())

    # ------------------------------------------------------------------ ingest connections
    def connect(self, camera_id: str, session):
        """Attach ``session`` as the camera's only ingest connection.

        Returns ``(recorder, replaced_session)``; ``recorder`` is None if it was evicted since
        ``get_or_create`` returned it (call ``get_or_create`` again).
        """
        with self.lock:
            r = self.recorders.get(camera_id)
            if r is None or r.lifecycle.state is RecorderState.STOPPED:
                return None, None
            old = self._ingest.get(camera_id)
            self._ingest[camera_id] = session
            # Under the lock: eviction checks "no session attached" under the same lock.
            r.on_connect()
        return r, old

    def disconnect(self, camera_id: str, session) -> bool:
        """Detach ``session``. If it was still the camera's ingest, the recorder goes IDLE (segment
        finalized). A session that was replaced by a newer one changes nothing. Returns True if it
        was the current session."""
        with self.lock:
            if self._ingest.get(camera_id) is not session:
                return False
            del self._ingest[camera_id]
            r = self.recorders.get(camera_id)
        if r is not None:
            r.mark_idle("disconnect")
        return True

    def is_connected(self, camera_id: str) -> bool:
        with self.lock:
            return camera_id in self._ingest

    def status(self, camera_id: str) -> dict:
        with self.lock:
            r = self.recorders.get(camera_id)
            connected = camera_id in self._ingest
        if r is None:
            return {"camera_id": camera_id, "state": "offline", "online": False, "connected": False,
                    "last_frame_age_seconds": None, "fps": 0.0, "viewers": 0}
        return {"camera_id": camera_id, "connected": connected, **r.status()}

    # ------------------------------------------------------------------ watchdog
    def tick(self) -> None:
        """One watchdog pass: idle timeout, eviction, ``is_online`` sync. Thread-safe."""
        with self.lock:
            items = list(self.recorders.items())
        for camera_id, r in items:
            if r.lifecycle.state is RecorderState.ACTIVE and r.lifecycle.silent_for() >= self.idle_timeout:
                r.mark_idle("idle_timeout")

        evicted = []
        with self.lock:
            for camera_id, r in list(self.recorders.items()):
                if camera_id in self._ingest:
                    continue
                idle = r.lifecycle.idle_for()
                if idle is not None and idle >= self.evict_after:
                    del self.recorders[camera_id]
                    # Before any new recorder of this camera can exist (it would be created after
                    # this lock is released), so its gauges are never removed by mistake.
                    r.detach_metrics()
                    evicted.append((camera_id, r))
        for camera_id, r in evicted:
            logger.info("Camera %s: recorder evicted after %.0f s idle", camera_id, self.evict_after)
            r.request_stop()
        for camera_id, r in evicted:
            r.join(self._join_timeout)

        self._sync_online()

    def _sync_online(self) -> None:
        """Write ``cameras.is_online`` for cameras whose ACTIVE state changed since the last write.
        Only cameras this process marked online are ever marked offline again."""
        if self._online_writer is None:
            return
        with self.lock:
            online_now = {cid for cid, r in self.recorders.items() if r.lifecycle.state is RecorderState.ACTIVE}
        for cid in sorted(online_now ^ self._published):
            online = cid in online_now
            try:
                self._online_writer(cid, online)
            except Exception as e:  # retried on the next tick
                logger.warning("Camera %s: cannot update is_online=%s: %s", cid, online, e)
                continue
            if online:
                self._published.add(cid)
            else:
                self._published.discard(cid)

    def _watchdog_loop(self) -> None:
        while not self._stop_event.wait(self._tick_seconds):
            try:
                self.tick()
            except Exception:
                logger.exception("Recorder watchdog tick failed")

    def start(self) -> None:
        """Start the watchdog (lifespan startup). Safe to call again after ``stop_all``."""
        with self.lock:
            self._closed = False
        if self._watchdog is None or not self._watchdog.is_alive():
            self._stop_event = threading.Event()
            self._watchdog = threading.Thread(target=self._watchdog_loop, name="recorder-watchdog", daemon=True)
            self._watchdog.start()

    def stop_all(self) -> None:
        """Stop the watchdog and every recorder; every open segment is finalized (lifespan shutdown)."""
        with self.lock:
            self._closed = True
            recorders = list(self.recorders.items())
            self.recorders.clear()
            self._ingest.clear()
            for _, r in recorders:
                r.detach_metrics()
        self._stop_event.set()
        if self._watchdog is not None and self._watchdog is not threading.current_thread():
            self._watchdog.join(self._join_timeout)
        for _, r in recorders:
            r.request_stop()
        for camera_id, r in recorders:
            if not r.join(self._join_timeout):
                logger.warning("Camera %s: recorder threads did not stop in %.0f s", camera_id, self._join_timeout)
        self._sync_online()
        if recorders:
            logger.info("Stopped %d recorder(s)", len(recorders))
