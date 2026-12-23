"""``WorkerService``: keeps one ``CameraPipeline`` per camera that is online in MediaMTX AND has person
detection enabled, and applies control messages from the API.

* ``tick`` (main loop, every ``WORKER_DISCOVERY_INTERVAL_SECONDS``): discovery → for a camera that just
  came online read its feature flags from the DB once (later changes arrive as ``features_changed``,
  like a legacy recorder that reads the flags when it is created) → start / stop pipelines → restart
  a pipeline whose thread died (5 s back-off) → mirror the online set into ``cameras.is_online``.
  A failed discovery keeps the current pipelines (MediaMTX restarting must not stop the AI).
* ``handle_control`` (subscriber thread): ``features_changed`` updates the flags and starts / stops /
  reconfigures the pipeline; ``zones_updated`` applies the zones carried by the message (or reloads
  them from the DB); ``embeddings_updated`` reloads the gallery from the shared volume.
* ``resync`` (after every control (re)subscribe): re-read flags, zones and galleries, since pub/sub
  does not keep what was published while the worker was disconnected.

Everything that changes ``pipelines`` / ``online`` / ``flags`` runs under one lock, so discovery and
control messages never race.
"""

import logging
import threading
import time
from typing import Callable, Optional

from app.core.metrics import DISCOVERY_ERRORS, WORKER_ONLINE_CAMERAS, WORKER_PIPELINES
from app.messaging.schemas import EMBEDDINGS_UPDATED, FEATURES_CHANGED, ZONES_UPDATED, ControlMessage

logger = logging.getLogger(__name__)

PD = "person_detection_enabled"
FR = "face_recognition_enabled"


class CameraUnknown(LookupError):
    """The camera has no row in the DB (pipeline factory)."""


def normalize_flags(state: Optional[dict]) -> dict:
    state = state or {}
    pd = bool(state.get(PD, False))
    return {PD: pd, FR: pd and bool(state.get(FR, False))}


class WorkerService:
    def __init__(self, *, discovery, pipeline_factory: Callable, flags_reader: Callable[[str], Optional[dict]],
                 zone_loader: Optional[Callable[[str], list]] = None,
                 gallery_loader: Optional[Callable[[str], object]] = None,
                 online_writer: Optional[Callable[[str, bool], None]] = None,
                 stop_timeout: float = 8.0, restart_backoff: float = 5.0,
                 clock: Callable[[], float] = time.monotonic):
        self.discovery = discovery
        self.pipeline_factory = pipeline_factory
        self.flags_reader = flags_reader
        self.zone_loader = zone_loader
        self.gallery_loader = gallery_loader
        self.online_writer = online_writer
        self.stop_timeout = stop_timeout
        self.restart_backoff = restart_backoff
        self._clock = clock

        self._lock = threading.RLock()
        self.pipelines: dict = {}
        self.online: set = set()
        self.flags: dict = {}
        self.unknown: set = set()          # online but not in the DB: ignored until they go offline
        self._retry_at: dict = {}          # camera -> clock time before which no (re)start is tried
        self._published: set = set()       # cameras this worker wrote is_online=true for
        self._discovery_failed = False
        self.last_tick: Optional[float] = None
        self.last_discovery_ok: Optional[float] = None
        self._closed = False

    # ------------------------------------------------------------------ discovery
    def tick(self) -> None:
        try:
            online = set(self.discovery.ready_cameras())
        except Exception as e:
            DISCOVERY_ERRORS.inc()
            if not self._discovery_failed:
                logger.warning("MediaMTX discovery failed (keeping %d pipeline(s)): %s", len(self.pipelines),
                               f"{type(e).__name__}: {e}"[:200])
            self._discovery_failed = True
            online = None
        else:
            if self._discovery_failed:
                logger.info("MediaMTX discovery restored")
            self._discovery_failed = False
            self.last_discovery_ok = self._clock()
        with self._lock:
            if self._closed:
                return
            if online is not None:
                self._update_online(online)
            self._reconcile()
        self._sync_online()
        self.last_tick = self._clock()

    def _update_online(self, online: set) -> None:
        for cid in sorted(self.online - online):
            logger.info("Camera %s: offline in MediaMTX", cid)
            self.flags.pop(cid, None)
            self.unknown.discard(cid)
            self._retry_at.pop(cid, None)
        still = self.online & online
        for cid in sorted(online - self.online):
            try:
                self.flags[cid] = normalize_flags(self.flags_reader(cid))
            except Exception as e:   # DB unreachable: try again on the next tick
                logger.warning("Camera %s: cannot read feature flags: %s", cid, type(e).__name__)
                continue
            logger.info("Camera %s: online in MediaMTX (person detection %s)", cid,
                        "on" if self.flags[cid][PD] else "off")
            still.add(cid)
        self.online = still
        WORKER_ONLINE_CAMERAS.set(len(self.online))

    def desired(self) -> set:
        return {cid for cid in self.online if self.flags.get(cid, {}).get(PD) and cid not in self.unknown}

    def _reconcile(self) -> None:
        desired = self.desired()
        for cid, p in list(self.pipelines.items()):
            if cid not in desired:
                self._stop(cid, "not needed")
            elif not p.is_alive():
                logger.error("Camera %s: pipeline thread died, restarting in %.0f s", cid, self.restart_backoff)
                self._stop(cid, "crashed")
                self._retry_at[cid] = self._clock() + self.restart_backoff
        now = self._clock()
        for cid in sorted(desired - set(self.pipelines)):
            if now >= self._retry_at.get(cid, 0.0):
                self._start(cid)
        WORKER_PIPELINES.set(len(self.pipelines))

    def _start(self, cid: str) -> None:
        try:
            pipeline = self.pipeline_factory(cid, dict(self.flags[cid]))
        except CameraUnknown:
            logger.warning("Camera %s: streams to MediaMTX but has no DB row, ignored", cid)
            self.unknown.add(cid)
            return
        except Exception:
            logger.exception("Camera %s: cannot create pipeline, retrying in %.0f s", cid, self.restart_backoff)
            self._retry_at[cid] = self._clock() + self.restart_backoff
            return
        pipeline.start()
        self.pipelines[cid] = pipeline
        self._retry_at.pop(cid, None)
        logger.info("Camera %s: pipeline started", cid)

    def _stop(self, cid: str, reason: str) -> None:
        pipeline = self.pipelines.pop(cid, None)
        if pipeline is None:
            return
        pipeline.request_stop()
        pipeline.join(self.stop_timeout)
        pipeline.detach_metrics()
        logger.info("Camera %s: pipeline stopped (%s)", cid, reason)

    def _sync_online(self) -> None:
        """``cameras.is_online`` follows MediaMTX's view (media_server mode). Only cameras this worker
        marked online are marked offline again; nothing is written on shutdown (the camera may still
        be streaming to MediaMTX)."""
        if self.online_writer is None:
            return
        with self._lock:
            online_now = set(self.online)
        for cid in sorted(online_now ^ self._published):
            online = cid in online_now
            try:
                self.online_writer(cid, online)
            except Exception as e:   # retried on the next tick
                logger.warning("Camera %s: cannot update is_online=%s: %s", cid, online, type(e).__name__)
                continue
            if online:
                self._published.add(cid)
            else:
                self._published.discard(cid)

    # ------------------------------------------------------------------ control
    def handle_control(self, msg: ControlMessage) -> None:
        cid = msg.camera_id
        if msg.type == FEATURES_CHANGED:
            with self._lock:
                if cid not in self.online:
                    return   # offline: its flags are read from the DB when it comes online
                flags = self.flags[cid]
                pipeline = self.pipelines.get(cid)
                if PD in msg.data:
                    flags[PD] = bool(msg.data[PD])
                    if not flags[PD]:
                        flags[FR] = False
                    if pipeline is not None:
                        pipeline.set_person_detection(flags[PD])
                if FR in msg.data:
                    flags[FR] = bool(msg.data[FR]) and flags[PD]
                    if pipeline is not None:
                        pipeline.set_face_recognition(flags[FR])
                logger.info("Camera %s: features changed: %s", cid, flags)
                self._reconcile()
        elif msg.type == ZONES_UPDATED:
            pipeline = self._pipeline(cid)
            if pipeline is None:
                return   # loaded from the DB when the pipeline starts
            zones = msg.data.get("zones")
            if zones is None and self.zone_loader is not None:
                zones = self.zone_loader(cid)
            if zones is not None:
                pipeline.set_zones(zones)
                logger.info("Camera %s: %d zone(s) applied", cid, len(zones))
        elif msg.type == EMBEDDINGS_UPDATED:
            pipeline = self._pipeline(cid)
            if pipeline is None or self.gallery_loader is None:
                return
            pipeline.set_gallery(self.gallery_loader(cid))
            logger.info("Camera %s: face gallery reloaded", cid)

    def _pipeline(self, cid: str):
        with self._lock:
            return self.pipelines.get(cid)

    def resync(self) -> None:
        """Reload flags (online cameras), zones and galleries (running pipelines) from the DB / disk."""
        with self._lock:
            for cid in list(self.online):
                try:
                    fresh = normalize_flags(self.flags_reader(cid))
                except Exception as e:
                    logger.warning("Camera %s: cannot re-read feature flags: %s", cid, type(e).__name__)
                    continue
                if fresh != self.flags.get(cid):
                    self.flags[cid] = fresh
                    pipeline = self.pipelines.get(cid)
                    if pipeline is not None:
                        pipeline.set_person_detection(fresh[PD])
                        pipeline.set_face_recognition(fresh[FR])
            pipelines = dict(self.pipelines)
            self._reconcile()
        for cid, pipeline in pipelines.items():
            try:
                if self.zone_loader is not None:
                    pipeline.set_zones(self.zone_loader(cid))
                if self.gallery_loader is not None:
                    pipeline.set_gallery(self.gallery_loader(cid))
            except Exception as e:
                logger.warning("Camera %s: state reload failed: %s", cid, type(e).__name__)

    # ------------------------------------------------------------------ shutdown
    def stop_all(self) -> None:
        with self._lock:
            self._closed = True
            pipelines = list(self.pipelines.items())
            self.pipelines.clear()
        for _, p in pipelines:
            p.request_stop()
        for cid, p in pipelines:
            if not p.join(self.stop_timeout):
                logger.warning("Camera %s: pipeline threads did not stop in %.0f s", cid, self.stop_timeout)
            p.detach_metrics()
        WORKER_PIPELINES.set(0)
        if pipelines:
            logger.info("Stopped %d pipeline(s)", len(pipelines))

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "online": sorted(self.online),
                "pipelines": sorted(self.pipelines),
                "unknown": sorted(self.unknown),
            }
