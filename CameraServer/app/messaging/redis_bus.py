"""Redis transport (P2-2): detections + events streams, ``control`` pub/sub. Formats: ``schemas.py``.

* ``StreamPublisher`` — one thread per process; the camera pipelines only append to a bounded buffer
  (never block on Redis). Batches ``XADD … MAXLEN ~ N`` through a non-transactional pipeline. On a
  Redis error the batch is dropped (stale detections are useless), counted, and the thread backs off
  (0.5 s doubling up to 5 s) until Redis answers again.
* ``RedisDetectionSink`` — ``ResultSink`` of the worker's pipelines: one ``detections:<id>`` entry per
  frame processed with AI on.
* ``StreamEventSink`` — ``EventSink`` of the worker's pipelines: own thread per camera, saves the
  snapshot on the shared volume, then ``XADD events`` (retried with backoff until it succeeds or the
  pipeline stops). That is all the worker does with an event: the ``events`` row and the notifications
  belong to the ``notifier`` consumer group (P2-3, ``app/event_consumer``). Before its first XADD the
  sink creates that group at ``$`` (idempotent), so events published before the consumer ever ran are
  still delivered to it.
* ``ensure_group`` — ``XGROUP CREATE … MKSTREAM``, BUSYGROUP ignored.
* ``ControlPublisher`` (API) / ``ControlSubscriber`` (worker) — ``control`` channel; the subscriber
  reconnects with backoff and calls ``on_subscribed`` after every (re)subscribe so the worker reloads
  state it may have missed while disconnected (pub/sub does not buffer).
"""

import logging
import queue
import threading
import time
from collections import deque
from typing import Callable, Optional

from app.core.logging import log_context
from app.core.metrics import (
    CONTROL_MESSAGES, DETECTION_LATENCY, EVENTS, EVENTS_DROPPED, REDIS_PUBLISH_DROPPED, REDIS_PUBLISH_ERRORS,
    REDIS_PUBLISHED,
)
from app.messaging.schemas import (
    CONTROL_CHANNEL, EVENTS_GROUP, EVENTS_STREAM, ControlMessage, MessageError, detections_stream, encode_detections,
    encode_event,
)
from app.pipeline.sinks import ResultSink
from app.services.event_sink import EventSink, IntrusionEvent

logger = logging.getLogger(__name__)


def _redis_errors():
    import redis

    return (redis.RedisError, OSError)


def connect(url: str, *, socket_timeout: float = 5.0, connect_timeout: float = 2.0):
    """A redis-py client (lazy: no connection until the first command)."""
    import redis

    return redis.Redis.from_url(
        url,
        socket_timeout=socket_timeout,
        socket_connect_timeout=connect_timeout,
        socket_keepalive=True,
        health_check_interval=10,
    )


def ensure_group(client, stream: str, group: str, start_id: str = "$") -> bool:
    """Create consumer group ``group`` on ``stream`` (and the stream). Returns True if it was created,
    False if it already existed."""
    import redis

    try:
        client.xgroup_create(stream, group, id=start_id, mkstream=True)
        return True
    except redis.ResponseError as e:
        if "BUSYGROUP" in str(e):
            return False
        raise


class _RateLimitedLog:
    def __init__(self, every: float = 10.0):
        self.every = every
        self._last = 0.0

    def __call__(self, level, msg, *args):
        now = time.monotonic()
        if now - self._last >= self.every:
            self._last = now
            logger.log(level, msg, *args)


# ============================================================================== detections

class StreamPublisher:
    """Shared background publisher for the ``detections:<id>`` streams."""

    def __init__(self, client, *, maxlen: int = 500, buffer_size: int = 512, batch_size: int = 64,
                 backoff_initial: float = 0.5, backoff_max: float = 5.0, stream_label: str = "detections"):
        self.client = client
        self.maxlen = int(maxlen)
        self.buffer_size = int(buffer_size)
        self.batch_size = int(batch_size)
        self.backoff_initial = backoff_initial
        self.backoff_max = backoff_max
        self.label = stream_label
        self._buf: deque = deque()
        self._cond = threading.Condition()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._log = _RateLimitedLog()
        self.connected: Optional[bool] = None   # None until the first flush
        self.published = 0

    def submit(self, stream: str, fields: dict, ts: Optional[float] = None) -> None:
        """Never blocks: a full buffer drops its oldest entry."""
        with self._cond:
            if len(self._buf) >= self.buffer_size:
                self._buf.popleft()
                REDIS_PUBLISH_DROPPED.inc()
            self._buf.append((stream, fields, ts))
            self._cond.notify()

    def pending(self) -> int:
        with self._cond:
            return len(self._buf)

    def start(self) -> None:
        if self._thread is None or not self._thread.is_alive():
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name="redis-publisher", daemon=True)
            self._thread.start()

    def stop(self, timeout: float = 3.0) -> bool:
        """Flush what is buffered (one attempt) and stop."""
        self._stop.set()
        with self._cond:
            self._cond.notify_all()
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout)
            return not self._thread.is_alive()
        return True

    def flush_once(self) -> int:
        """Send up to ``batch_size`` buffered entries; returns how many were sent (raises on error)."""
        with self._cond:
            batch = [self._buf.popleft() for _ in range(min(len(self._buf), self.batch_size))]
        if not batch:
            return 0
        try:
            pipe = self.client.pipeline(transaction=False)
            for stream, fields, _ in batch:
                pipe.xadd(stream, fields, maxlen=self.maxlen, approximate=True)
            pipe.execute()
        except Exception:
            REDIS_PUBLISH_ERRORS.labels(self.label).inc(len(batch))
            raise
        now = time.time()
        for _, _, ts in batch:
            if ts is not None:
                DETECTION_LATENCY.observe(max(0.0, now - ts))
        REDIS_PUBLISHED.labels(self.label).inc(len(batch))
        self.published += len(batch)
        return len(batch)

    def _run(self) -> None:
        errors = _redis_errors()
        backoff = self.backoff_initial
        while True:
            with self._cond:
                while not self._buf and not self._stop.is_set():
                    self._cond.wait(0.5)
                if not self._buf and self._stop.is_set():
                    return
            try:
                self.flush_once()
                if self.connected is False:
                    logger.info("Redis publisher: connection restored")
                self.connected = True
                backoff = self.backoff_initial
            except errors as e:
                self.connected = False
                self._log(logging.WARNING, "Redis publisher: XADD failed (%s), retrying in %.1f s",
                          type(e).__name__, backoff)
                if self._stop.is_set():
                    return
                self._stop.wait(backoff)
                backoff = min(backoff * 2, self.backoff_max)
            except Exception:
                logger.exception("Redis publisher: unexpected error")
                self._stop.wait(1.0)


class RedisDetectionSink(ResultSink):
    def __init__(self, publisher: StreamPublisher, camera_id: str):
        self.publisher = publisher
        self.stream = detections_stream(camera_id)

    def publish(self, result) -> None:
        if not result.ai:
            return
        self.publisher.submit(self.stream, encode_detections(result), result.ts)


# ============================================================================== events

class StreamEventSink(EventSink):
    """Snapshot → ``XADD events`` (see module doc). ``attempts=None`` retries until the pipeline stops;
    events still queued then are dropped and counted (``events_dropped_total``)."""

    def __init__(self, camera_id: str, client, *, maxlen: int = 10000, group: Optional[str] = EVENTS_GROUP,
                 snapshot_writer: Optional[Callable] = None, attempts: Optional[int] = None,
                 retry_initial: float = 0.5, retry_max: float = 5.0, maxsize: int = 50):
        self.camera_id = camera_id
        self.client = client
        self.maxlen = int(maxlen)
        self.group = group
        self._group_ready = group is None
        if snapshot_writer is None:
            from app.services.file_service import FileLoader

            snapshot_writer = FileLoader.save_snapshot
        self.snapshot_writer = snapshot_writer
        self.attempts = None if attempts is None else max(1, int(attempts))
        self.retry_initial = retry_initial
        self.retry_max = retry_max
        self._queue: "queue.Queue[IntrusionEvent]" = queue.Queue(maxsize=maxsize)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name=f"events-{camera_id[:8]}", daemon=True)
        self._log = _RateLimitedLog()
        self.published = 0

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

    def process(self, event: IntrusionEvent) -> bool:
        """Returns True if the event reached the ``events`` stream."""
        with log_context(camera_id=event.camera_id, event_id=event.id):
            if event.frame is not None:
                try:
                    _, event.snapshot_path = self.snapshot_writer(
                        event.frame, event.camera_id, event.id, event.detected_at.astimezone().replace(tzinfo=None))
                except Exception as exc:
                    logger.error("Snapshot not saved: %s", exc)
                event.frame = None   # free the frame early; the consumer reads the file from disk

            published = self._xadd(encode_event(event))
            if published:
                self.published += 1
                REDIS_PUBLISHED.labels("events").inc()
            else:
                REDIS_PUBLISH_ERRORS.labels("events").inc()
                EVENTS.labels("stream_error").inc()
                logger.error("Event lost: not added to the '%s' stream (pipeline stopping or %s attempts failed)",
                             EVENTS_STREAM, self.attempts)
            return published

    def _xadd(self, fields: dict) -> bool:
        errors = _redis_errors()
        wait = self.retry_initial
        attempt = 0
        while True:
            attempt += 1
            try:
                if not self._group_ready:
                    ensure_group(self.client, EVENTS_STREAM, self.group, "$")
                    self._group_ready = True
                self.client.xadd(EVENTS_STREAM, fields, maxlen=self.maxlen, approximate=True)
                return True
            except errors as e:
                self._log(logging.WARNING, "XADD %s failed (attempt %d), retrying: %s", EVENTS_STREAM, attempt,
                          type(e).__name__)
                if (self.attempts is not None and attempt >= self.attempts) or self._stop.wait(wait):
                    return False
                wait = min(wait * 2, self.retry_max)


# ============================================================================== control

class NullControlPublisher:
    """REDIS_URL not set: nothing to tell (legacy_ws without a worker)."""

    enabled = False

    def publish(self, message: ControlMessage) -> int:
        return 0

    def ping(self) -> bool:
        return False


class ControlPublisher:
    """API side. ``publish`` returns the number of subscribed workers, or -1 if Redis failed (logged;
    the request still succeeds: the DB / disk already hold the new state, a worker reloads it when
    it resubscribes or restarts)."""

    enabled = True

    def __init__(self, client):
        self.client = client

    def publish(self, message: ControlMessage) -> int:
        try:
            receivers = int(self.client.publish(CONTROL_CHANNEL, message.encode()))
        except _redis_errors() as e:
            logger.warning("Control message %s for camera %s not sent: %s", message.type, message.camera_id,
                           type(e).__name__)
            return -1
        CONTROL_MESSAGES.labels(message.type, "sent").inc()
        return receivers

    def ping(self) -> bool:
        try:
            return bool(self.client.ping())
        except _redis_errors():
            return False


def build_control_publisher(settings):
    if not settings.redis_url:
        return NullControlPublisher()
    # Short timeouts: published from request threads, a dead Redis must not hold them.
    return ControlPublisher(connect(settings.redis_url, socket_timeout=1.0, connect_timeout=1.0))


class ControlSubscriber:
    """Worker side: one thread, ``handler(ControlMessage)`` per valid message."""

    def __init__(self, client, handler: Callable[[ControlMessage], None], *,
                 on_subscribed: Optional[Callable[[], None]] = None,
                 backoff_initial: float = 0.5, backoff_max: float = 10.0, poll_seconds: float = 1.0):
        self.client = client
        self.handler = handler
        self.on_subscribed = on_subscribed
        self.backoff_initial = backoff_initial
        self.backoff_max = backoff_max
        self.poll_seconds = poll_seconds
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._log = _RateLimitedLog()
        self.connected = False
        self.subscriptions = 0

    def start(self) -> None:
        if self._thread is None or not self._thread.is_alive():
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name="control-subscriber", daemon=True)
            self._thread.start()

    def stop(self, timeout: float = 3.0) -> bool:
        self._stop.set()
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout)
            return not self._thread.is_alive()
        return True

    def dispatch(self, data) -> bool:
        """Decode + handle one raw message. Returns False for an invalid one."""
        try:
            message = ControlMessage.decode(data)
        except MessageError as e:
            CONTROL_MESSAGES.labels("invalid", "applied").inc()
            logger.warning("Ignoring control message: %s", e)
            return False
        try:
            self.handler(message)
        except Exception:
            logger.exception("Control message %s for camera %s failed", message.type, message.camera_id)
            return False
        CONTROL_MESSAGES.labels(message.type, "applied").inc()
        return True

    def _run(self) -> None:
        errors = _redis_errors()
        backoff = self.backoff_initial
        while not self._stop.is_set():
            pubsub = None
            try:
                pubsub = self.client.pubsub(ignore_subscribe_messages=True)
                pubsub.subscribe(CONTROL_CHANNEL)
                self.connected = True
                self.subscriptions += 1
                if self.subscriptions > 1:
                    logger.info("Control channel: resubscribed")
                backoff = self.backoff_initial
                if self.on_subscribed is not None:
                    try:
                        self.on_subscribed()   # reload what may have changed while we were away
                    except Exception:
                        logger.exception("Control channel: state reload after subscribe failed")
                while not self._stop.is_set():
                    msg = pubsub.get_message(timeout=self.poll_seconds)
                    if msg and msg.get("type") == "message":
                        self.dispatch(msg.get("data"))
            except errors as e:
                self._log(logging.WARNING, "Control channel: %s, reconnecting in %.1f s", type(e).__name__, backoff)
            except Exception:
                logger.exception("Control channel: unexpected error")
            finally:
                self.connected = False
                if pubsub is not None:
                    try:
                        pubsub.close()
                    except Exception:
                        pass
            if self._stop.wait(backoff):
                break
            backoff = min(backoff * 2, self.backoff_max)

