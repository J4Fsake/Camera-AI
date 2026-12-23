"""Intrusion events: dedupe, hand-off from the camera worker, persistence and notification.

Flow (P1-7)::

    worker loop ──publish_event()──▶ EventDeduper ──▶ EventSink.emit()   (non-blocking, never waits)
                                                        │ queue full → events_dropped_total
                                                        ▼
                                          sink thread: snapshot (raw frame) → events row
                                          → NotificationService (retries) → notify_status

Two implementations of ``EventSink``; dedupe stays on the producer side in ``publish_event``:

* ``LocalEventSink`` (below) — ``PIPELINE_MODE=legacy_ws``: the API's recorders store and notify
  in-process, as in P1-7 (no Redis needed).
* ``app.messaging.redis_bus.StreamEventSink`` — the AI worker (``media_server``): snapshot →
  ``XADD events`` only; the event consumer (``python -m app.event_consumer``, P2-3) stores the row and
  notifies, at-least-once with ``notification_log`` for idempotency.
"""

import abc
import logging
import os
import queue
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable, List, Optional, Tuple

from app.core.logging import log_context
from app.core.metrics import EVENTS, EVENTS_DROPPED

logger = logging.getLogger(__name__)

UNKNOWN = "unknown"


@dataclass
class IntrusionEvent:
    camera_id: str
    user_id: str
    track_id: int
    zone_ids: List[Optional[str]]
    zone_names: List[str]
    identity_name: Optional[str]          # None = not recognised
    identity_score: float
    started_at: datetime                  # when the person entered the zone (aware, UTC)
    detected_at: datetime                 # when the hold time was reached (aware, UTC)
    frame: object = field(default=None, repr=False)   # raw BGR frame (nothing drawn on it)
    bbox: Optional[Tuple[float, float, float, float]] = None
    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    type: str = "intrusion"
    snapshot_path: Optional[str] = None   # relative to SAVED_IMAGES_PATH
    notify_status: dict = field(default_factory=dict)

    @property
    def identity_key(self) -> str:
        return self.identity_name or UNKNOWN

    def dedupe_keys(self) -> List[Tuple[str, str, str]]:
        """One key per zone: ``(camera_id, zone id (or name), identity or "unknown")``."""
        zones = [str(zid) if zid else f"name:{name}" for zid, name in zip(self.zone_ids, self.zone_names)]
        return [(self.camera_id, z, self.identity_key) for z in (zones or ["?"])]

    def message(self) -> Tuple[str, str]:
        zones = ", ".join(self.zone_names) or "?"
        when = self.detected_at.astimezone().strftime("%Y-%m-%d %H:%M:%S")
        if self.identity_name:
            body = f"{self.identity_name} đã đi vào zone: {zones} (lúc {when})"
        else:
            body = f"Người lạ xâm nhập vào zone: {zones} (lúc {when})"
        return "INTRUSION WARNING", body

    def to_row(self) -> dict:
        return {
            "id": self.id,
            "camera_id": self.camera_id,
            "user_id": self.user_id,
            "type": self.type,
            "zone_ids": [z for z in self.zone_ids if _is_uuid(z)],
            "zone_names": list(self.zone_names),
            "identity_name": self.identity_name,
            "identity_score": float(self.identity_score) if self.identity_name else None,
            "track_id": int(self.track_id),
            "started_at": self.started_at.isoformat(),
            "snapshot_path": self.snapshot_path,
            "notify_status": self.notify_status,
        }


def _is_uuid(value) -> bool:
    try:
        uuid.UUID(str(value))
        return True
    except (ValueError, TypeError):
        return False


def utc_from_timestamp(ts: float) -> datetime:
    return datetime.fromtimestamp(ts, timezone.utc)


# ---------------------------------------------------------------------------- dedupe

class EventDeduper:
    """Cooldown per ``(camera, zone, identity)`` key. Single-threaded (the camera worker).

    ``fresh_keys`` returns the keys of an event that are out of cooldown (empty → duplicate);
    ``commit`` starts their cooldown once the event was actually accepted, so an event dropped on a
    full queue does not silence the next one. Expired keys are pruned, so memory stays bounded.
    """

    def __init__(self, cooldown_seconds: float, clock: Callable[[], float] = time.monotonic):
        self.cooldown = float(cooldown_seconds)
        self._clock = clock
        self._last: dict = {}

    def fresh_keys(self, event: IntrusionEvent) -> list:
        now = self._clock()
        self._prune(now)
        return [k for k in event.dedupe_keys() if now - self._last.get(k, float("-inf")) >= self.cooldown]

    def commit(self, keys) -> None:
        now = self._clock()
        for k in keys:
            self._last[k] = now

    def reset(self) -> None:
        self._last.clear()

    def _prune(self, now: float) -> None:
        if len(self._last) > 256:
            self._last = {k: t for k, t in self._last.items() if now - t < self.cooldown}

    def __len__(self) -> int:
        return len(self._last)


# ---------------------------------------------------------------------------- sink interface

class EventSink(abc.ABC):
    """Destination of intrusion events. ``emit`` is called on the camera worker thread and must
    never block; it returns False if the event was not accepted (counted as dropped by the caller)."""

    @abc.abstractmethod
    def emit(self, event: IntrusionEvent) -> bool: ...

    def queue_depth(self) -> int:
        return 0

    def start(self) -> None:
        pass

    def request_stop(self) -> None:
        pass

    def join(self, timeout: float = 5.0) -> bool:
        return True


def publish_event(event: IntrusionEvent, deduper: EventDeduper, sink: EventSink, frame=None) -> str:
    """Dedupe then emit. ``frame`` (optional) is copied into the event only if it passes dedupe.
    Returns ``created``, ``deduped`` or ``dropped``."""
    keys = deduper.fresh_keys(event)
    if not keys:
        EVENTS.labels("deduped").inc()
        return "deduped"
    if frame is not None:
        event.frame = frame.copy()
    if not sink.emit(event):
        EVENTS_DROPPED.labels(event.camera_id).inc()
        logger.warning("Camera %s: event queue full, intrusion event dropped", event.camera_id)
        return "dropped"
    deduper.commit(keys)
    EVENTS.labels("created").inc()
    return "created"


# ---------------------------------------------------------------------------- in-process sink

class LocalEventSink(EventSink):
    """Bounded in-memory queue + one thread per camera (legacy_ws mode; media_server uses Redis Streams).

    Per event: save the raw-frame snapshot, insert the ``events`` row **before** notifying, deliver
    to the owner's notification accounts (cached, see ``notification_accounts``), then write the
    result into ``notify_status``. A DB failure (e.g. the migration is not applied yet) is logged and
    the alert is still sent. Events still queued when the recorder stops are dropped (counted).
    """

    def __init__(self, camera_id: str, *, notifier_factory: Optional[Callable] = None,
                 accounts=None, repository=None, snapshot_writer: Optional[Callable] = None,
                 snapshot_root: Optional[str] = None, maxsize: int = 50):
        self.camera_id = camera_id
        self._queue: "queue.Queue[IntrusionEvent]" = queue.Queue(maxsize=maxsize)
        self._stop = threading.Event()

        if notifier_factory is None:
            from app.services.notification_service import NotificationService as notifier_factory
        if accounts is None:
            from app.services.notification_accounts import account_cache as accounts
        if repository is None:
            from app.database.repositories.event_repository import EventRepository as repository
        if snapshot_writer is None:
            from app.services.file_service import FileLoader

            snapshot_writer = FileLoader.save_snapshot
        self.snapshot_root = snapshot_root
        self.notifier = notifier_factory(stop_event=self._stop)
        self.accounts = accounts
        self.repository = repository
        self.snapshot_writer = snapshot_writer
        self._thread = threading.Thread(target=self._run, name=f"events-{camera_id[:8]}", daemon=True)

    # -- EventSink
    def emit(self, event: IntrusionEvent) -> bool:
        if self._stop.is_set():
            return False
        try:
            self._queue.put_nowait(event)
            return True
        except queue.Full:
            return False

    def queue_depth(self) -> int:
        return self._queue.qsize()

    def start(self) -> None:
        self._thread.start()

    def request_stop(self) -> None:
        self._stop.set()

    def join(self, timeout: float = 5.0) -> bool:
        if self._thread.is_alive() and self._thread is not threading.current_thread():
            self._thread.join(timeout)
        return not self._thread.is_alive()

    @property
    def thread(self) -> threading.Thread:
        return self._thread

    # -- worker
    def _run(self) -> None:
        try:
            while not self._stop.is_set():
                try:
                    event = self._queue.get(timeout=0.5)
                except queue.Empty:
                    continue
                try:
                    self.process(event)
                except Exception:
                    logger.exception("Camera %s: event %s failed", self.camera_id, event.id)
        finally:
            left = 0
            while True:
                try:
                    self._queue.get_nowait()
                    left += 1
                except queue.Empty:
                    break
            if left:
                EVENTS_DROPPED.labels(self.camera_id).inc(left)
                logger.warning("Camera %s: %d queued event(s) dropped on stop", self.camera_id, left)
            self.notifier.close()

    def process(self, event: IntrusionEvent) -> None:
        with log_context(camera_id=event.camera_id, event_id=event.id):
            image_path = None
            if event.frame is not None:
                try:
                    image_path, event.snapshot_path = self.snapshot_writer(
                        event.frame, event.camera_id, event.id, event.detected_at.astimezone().replace(tzinfo=None))
                except Exception as exc:
                    logger.error("Snapshot not saved: %s", exc)
                event.frame = None   # free the frame early
            elif event.snapshot_path:
                # Saved upstream (snapshot already on disk): attach the file if it is there.
                root = self.snapshot_root
                if root is None:
                    from app.core.config import SAVED_IMAGES_PATH as root
                image_path = snapshot_abspath(root, event.snapshot_path)

            stored = True
            try:
                self.repository.insert(event.to_row())
            except Exception as exc:
                stored = False
                EVENTS.labels("db_error").inc()
                logger.warning("Event row not stored (alert is still sent): %s", _short(exc))

            accounts = self.accounts.get(event.user_id)
            subject, body = event.message()
            event.notify_status = self.notifier.notify(accounts, subject, body, image_path)
            logger.info("Intrusion event: zones=%s identity=%s notify=%s", event.zone_names,
                        event.identity_key, {c: s["status"] for c, s in event.notify_status.items()})

            if stored:
                try:
                    self.repository.update_notify_status(event.id, event.notify_status)
                except Exception as exc:
                    logger.warning("notify_status not stored: %s", _short(exc))


def snapshot_abspath(root: str, relative: Optional[str]) -> Optional[str]:
    """Absolute path of a snapshot stored as ``relative`` (forward slashes) under ``root``, or None
    if there is no such file."""
    if not relative:
        return None
    path = os.path.join(root, *relative.split("/"))
    return path if os.path.isfile(path) else None


def _short(exc: Exception) -> str:
    return f"{type(exc).__name__}: {exc}"[:300]
