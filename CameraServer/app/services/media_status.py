"""Camera status in ``PIPELINE_MODE=media_server`` (P2-4, fixes BUG-22).

In media_server mode the API has no recorder per camera: cameras publish to MediaMTX and the AI runs
in the worker. The live page still needs a correct online indicator, so the API asks MediaMTX itself:

* a thread polls ``GET /v3/paths/list`` (internal credential) every ``MEDIA_STATUS_POLL_SECONDS``;
  a ``cam/<uuid>`` path that is ready = the camera is online (publishing). The same snapshot drives
  ``cameras.is_online`` (written only on change, like ``CameraManager`` in legacy mode), so the flag no
  longer depends on the worker being up. After ``fail_threshold`` failed polls in a row every camera
  counts as offline (nobody can watch it while MediaMTX is unreachable);
* ``status(camera_id)`` answers ``GET /cameras/{id}/status`` with the same keys as the legacy recorder
  (``state``, ``online``, ``connected``, ``fps``, ``viewers`` …) plus MediaMTX details (bitrate, readers)
  and the AI state read from the newest ``detections:<id>`` entry (worker running for this camera or not).
"""

import logging
import threading
import time
from typing import Callable, Optional

from app.core.metrics import MEDIA_STATUS_ERRORS
from app.messaging.schemas import MessageError, decode_detections, detections_stream
from app.worker.discovery import camera_id_from_path, path_is_ready

logger = logging.getLogger(__name__)

# A detections entry younger than this means the worker is processing the camera.
AI_FRESH_SECONDS = 5.0
# MediaMTX reader types that are browser viewers (the worker reads over RTSP).
_VIEWER_READERS = {"webRTCSession", "hlsMuxer"}


def _default_online_writer(camera_id: str, online: bool) -> None:
    from app.database.repositories.camera_repository import CameraRepository

    CameraRepository.set_online(camera_id, online)


class MediaServerStatus:
    def __init__(self, client, *, redis_client=None,
                 online_writer: Optional[Callable[[str, bool], None]] = _default_online_writer,
                 poll_seconds: float = 2.0, fail_threshold: int = 3,
                 clock: Callable[[], float] = time.monotonic, wall_clock: Callable[[], float] = time.time):
        self.client = client              # app.worker.discovery.MediaMTXClient (list_paths)
        self.redis = redis_client         # sync redis client or None
        self.online_writer = online_writer
        self.poll_seconds = poll_seconds
        self.fail_threshold = fail_threshold
        self.clock = clock
        self.wall_clock = wall_clock
        self._lock = threading.Lock()
        self._paths: dict = {}            # camera_id -> summary dict
        self._bytes: dict = {}            # camera_id -> (bytesReceived, clock) of the previous poll
        self._failures = 0
        self._reachable: Optional[bool] = None
        self._published: set = set()      # cameras this process marked is_online = true
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    # ------------------------------------------------------------------ polling
    def poll_once(self) -> bool:
        try:
            items = self.client.list_paths()
        except Exception as e:
            MEDIA_STATUS_ERRORS.inc()
            with self._lock:
                self._failures += 1
                failed_out = self._failures >= self.fail_threshold
                if failed_out:
                    self._paths = {}
                    self._bytes = {}
                was = self._reachable
                self._reachable = False
            if was is not False:
                logger.warning("MediaMTX API unreachable for camera status: %s", type(e).__name__)
            if failed_out:
                self._sync_online()
            return False

        now = self.clock()
        paths, prev = {}, self._bytes
        new_bytes = {}
        for item in items:
            cid = camera_id_from_path(item.get("name", ""))
            if cid is None:
                continue
            readers = item.get("readers") or []
            received = item.get("bytesReceived")
            bitrate = None
            if isinstance(received, (int, float)):
                new_bytes[cid] = (received, now)
                if cid in prev and now > prev[cid][1] and received >= prev[cid][0]:
                    bitrate = round((received - prev[cid][0]) * 8 / (now - prev[cid][1]) / 1000.0, 1)
            paths[cid] = {
                "ready": path_is_ready(item),
                "publisher": item.get("source") is not None,
                "readers": len(readers),
                "viewers": sum(1 for r in readers if isinstance(r, dict) and r.get("type") in _VIEWER_READERS),
                "bitrate_kbps": bitrate,
            }
        with self._lock:
            self._paths = paths
            self._bytes = new_bytes
            self._failures = 0
            was = self._reachable
            self._reachable = True
        if was is False:
            logger.info("MediaMTX API reachable again")
        self._sync_online()
        return True

    def online_cameras(self) -> set:
        with self._lock:
            return {cid for cid, p in self._paths.items() if p["ready"]}

    def _sync_online(self) -> None:
        if self.online_writer is None:
            return
        online_now = self.online_cameras()
        for cid in sorted(online_now ^ self._published):
            online = cid in online_now
            try:
                self.online_writer(cid, online)
            except Exception as e:   # retried on the next poll
                logger.warning("Camera %s: cannot update is_online=%s: %s", cid, online, type(e).__name__)
                continue
            if online:
                self._published.add(cid)
            else:
                self._published.discard(cid)

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.poll_once()
            except Exception:
                logger.exception("Camera status poll failed")
            self._stop.wait(self.poll_seconds)

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="media-status", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout)
        self._thread = None

    # ------------------------------------------------------------------ status
    def _ai_status(self, camera_id: str) -> Optional[dict]:
        if self.redis is None:
            return None
        try:
            newest = self.redis.xrevrange(detections_stream(camera_id), count=1)
        except Exception as e:
            logger.debug("Camera %s: cannot read detections for status: %s", camera_id, type(e).__name__)
            return None
        if not newest:
            return {"active": False, "fps": 0.0, "last_detection_age_seconds": None}
        try:
            entry = decode_detections(newest[0][1])
        except MessageError:
            return None
        age = max(0.0, self.wall_clock() - entry["ts"])
        active = age < AI_FRESH_SECONDS
        return {"active": active, "fps": entry["fps"] if active else 0.0,
                "last_detection_age_seconds": round(age, 1)}

    def status(self, camera_id: str) -> dict:
        with self._lock:
            path = self._paths.get(camera_id)
            reachable = self._reachable
        if path is None:
            state = "offline"
        else:
            state = "active" if path["ready"] else "idle"
        ai = self._ai_status(camera_id)
        online = state == "active"
        body = {
            "camera_id": camera_id,
            "state": state,
            "online": online,
            "connected": bool(path and path["publisher"]),
            "last_frame_age_seconds": None,
            "fps": ai["fps"] if (ai and online) else 0.0,
            "viewers": path["viewers"] if path else 0,
            "source": "mediamtx",
            "media_server_reachable": bool(reachable),
            "readers": path["readers"] if path else 0,
            "bitrate_kbps": path["bitrate_kbps"] if path else None,
            "ai": ai,
        }
        return body


def build_media_status(settings) -> MediaServerStatus:
    from app.worker.discovery import MediaMTXClient

    redis_client = None
    if settings.redis_url:
        from app.messaging.redis_bus import connect

        redis_client = connect(settings.redis_url, socket_timeout=1.0, connect_timeout=1.0)
    return MediaServerStatus(
        MediaMTXClient(settings.mediamtx_api_url, settings.mediamtx_internal_user,
                       settings.mediamtx_internal_password, timeout=2.0),
        redis_client=redis_client,
        poll_seconds=settings.media_status_poll_seconds,
    )
