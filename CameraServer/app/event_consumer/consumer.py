"""Redis Streams consumer-group loop for the ``events`` stream (P2-3). Delivery is at-least-once:

* ``XREADGROUP GROUP <group> <consumer> COUNT n BLOCK ms STREAMS events >`` takes new entries; an entry
  is ``XACK``-ed only after ``EventProcessor`` reports success, or after it was moved to the DLQ.
* At start the consumer re-reads its own pending entries (``XREADGROUP … 0``): what it was working on
  when it was killed. Entries of other (dead) consumers, and entries whose delivery failed, are taken
  over by ``XAUTOCLAIM`` once idle for ``min_idle_ms`` (every ``claim_interval`` seconds). That idle
  time is the retry delay. While a delivery runs, the entry's idle time is reset after every recipient
  (``XCLAIM … JUSTID``, which does not count as a delivery), so a slow entry is not stolen.
* The delivery count comes from ``XPENDING``. An entry that failed its ``max_deliveries``-th delivery,
  or is claimed again after that (a poison message that crashed the consumer each time), goes to
  ``events:dlq`` and is ACKed in one ``MULTI``; an undecodable entry goes there at once.
* ``run(stop)`` checks ``stop`` only between batches: a SIGTERM finishes the current batch first.
  ``abort`` (second signal) also interrupts the current notification backoff; the unfinished entries
  stay pending and are redelivered.
"""

import logging
import threading
import time
from typing import Callable, Optional

from app.core.logging import log_context
from app.core.metrics import (
    DLQ_SIZE, EVENT_CONSUMER_MESSAGES, EVENT_CONSUMER_SECONDS, EVENT_DELIVERY_LATENCY, REDIS_STREAM_PENDING,
)
from app.messaging.redis_bus import ensure_group
from app.messaging.schemas import (
    EVENTS_DLQ_STREAM, EVENTS_GROUP, EVENTS_STREAM, MessageError, _fields, _text, decode_event, encode_dlq,
)

logger = logging.getLogger(__name__)


def _redis_errors():
    import redis

    return (redis.RedisError, OSError)


class EventConsumer:
    def __init__(self, client, processor, *, consumer: str, group: str = EVENTS_GROUP,
                 stream: str = EVENTS_STREAM, dlq_stream: str = EVENTS_DLQ_STREAM, dlq_maxlen: int = 10_000,
                 start_id: str = "$", batch_size: int = 10, block_ms: int = 2000, min_idle_ms: int = 30_000,
                 claim_interval: float = 5.0, max_deliveries: int = 5, gauge_interval: float = 5.0,
                 abort: Optional[threading.Event] = None, clock: Callable[[], float] = time.monotonic):
        self.client = client
        self.processor = processor
        self.consumer = consumer
        self.group = group
        self.stream = stream
        self.dlq_stream = dlq_stream
        self.dlq_maxlen = int(dlq_maxlen)
        self.start_id = start_id
        self.batch_size = int(batch_size)
        self.block_ms = int(block_ms)
        self.min_idle_ms = int(min_idle_ms)
        self.claim_interval = float(claim_interval)
        self.max_deliveries = int(max_deliveries)
        self.gauge_interval = float(gauge_interval)
        self.abort = abort or threading.Event()
        self._clock = clock
        self._next_claim = 0.0
        self._next_gauges = 0.0
        self.recovered = False
        self.redis_ok: Optional[bool] = None
        self.last_progress = clock()
        self.pending = 0
        self.dlq_size = 0
        self.counts = {"acked": 0, "retry": 0, "dlq": 0, "invalid": 0, "trimmed": 0}

    # ------------------------------------------------------------------ setup / gauges
    def ensure_group(self) -> None:
        if ensure_group(self.client, self.stream, self.group, self.start_id):
            logger.info("Created consumer group '%s' on '%s' at %s", self.group, self.stream, self.start_id)

    def refresh_gauges(self) -> None:
        summary = self.client.xpending(self.stream, self.group)
        self.pending = int(summary.get("pending", 0) if isinstance(summary, dict) else summary[0])
        self.dlq_size = int(self.client.xlen(self.dlq_stream))
        REDIS_STREAM_PENDING.labels(self.stream, self.group).set(self.pending)
        DLQ_SIZE.labels(self.dlq_stream).set(self.dlq_size)

    def _count(self, outcome: str, n: int = 1) -> None:
        self.counts[outcome] = self.counts.get(outcome, 0) + n
        EVENT_CONSUMER_MESSAGES.labels(outcome).inc(n)

    # ------------------------------------------------------------------ redis helpers
    def deliveries(self, msg_id) -> int:
        rows = self.client.xpending_range(self.stream, self.group, min=msg_id, max=msg_id, count=1)
        return int(rows[0]["times_delivered"]) if rows else 1

    def touch(self, msg_id) -> None:
        """Reset the entry's idle time (keeps XAUTOCLAIM of other consumers away); not a delivery."""
        self.last_progress = self._clock()
        try:
            self.client.xclaim(self.stream, self.group, self.consumer, min_idle_time=0,
                               message_ids=[msg_id], justid=True)
        except _redis_errors() as e:
            logger.debug("XCLAIM JUSTID failed: %s", type(e).__name__)

    def to_dlq(self, msg_id, fields, *, reason: str, deliveries: int, error: Optional[str] = None,
               notify_status: Optional[dict] = None) -> None:
        entry = encode_dlq(fields or {}, reason=reason, source_id=_text(msg_id), deliveries=deliveries,
                           consumer=self.consumer, error=error, notify_status=notify_status)
        pipe = self.client.pipeline(transaction=True)
        pipe.xadd(self.dlq_stream, entry, maxlen=self.dlq_maxlen, approximate=True)
        pipe.xack(self.stream, self.group, msg_id)
        pipe.execute()
        self._count("invalid" if reason == "invalid" else "dlq")
        logger.error("Event entry %s moved to %s after %d deliveries (%s): %s", _text(msg_id), self.dlq_stream,
                     deliveries, reason, (error or "")[:300])

    # ------------------------------------------------------------------ one entry
    def handle(self, msg_id, fields, deliveries: int = 1) -> str:
        """Process one entry; returns its outcome (acked | retry | dlq | invalid | trimmed). Redis errors
        propagate (the entry stays pending and is redelivered)."""
        self.last_progress = self._clock()
        if fields is None:      # pending entry trimmed from the stream (MAXLEN) before we got to it
            self.client.xack(self.stream, self.group, msg_id)
            self._count("trimmed")
            logger.error("Event entry %s was trimmed from '%s' before delivery: event lost", _text(msg_id),
                         self.stream)
            return "trimmed"
        if deliveries > self.max_deliveries:
            self.to_dlq(msg_id, fields, reason="max_deliveries", deliveries=deliveries,
                        error="delivery count exceeded before processing (consumer crashed on this entry?)")
            return "dlq"
        try:
            event = decode_event(fields)
        except MessageError as e:
            self.to_dlq(msg_id, fields, reason="invalid", deliveries=deliveries, error=str(e))
            return "invalid"

        started = time.perf_counter()
        with log_context(camera_id=event.camera_id, event_id=event.id):
            try:
                result = self.processor.process(event, touch=lambda: self.touch(msg_id))
                ack, error, status = result.ack, result.error, result.notify_status
            except Exception as e:   # a bug in the processor: treat like a failed delivery
                logger.exception("Event %s: processing failed", event.id)
                ack, error, status = False, f"{type(e).__name__}: {e}"[:300], {}
            EVENT_CONSUMER_SECONDS.observe(time.perf_counter() - started)

            if ack:
                self.client.xack(self.stream, self.group, msg_id)
                self._count("acked")
                try:
                    EVENT_DELIVERY_LATENCY.observe(max(0.0, time.time() - float(_fields(fields).get("ts", 0))))
                except ValueError:
                    pass
                return "acked"
            if deliveries >= self.max_deliveries:
                self.to_dlq(msg_id, fields, reason="max_deliveries", deliveries=deliveries, error=error,
                            notify_status=status)
                return "dlq"
            self._count("retry")
            logger.warning("Event %s: delivery %d/%d failed, retry after %.0f s: %s", event.id, deliveries,
                           self.max_deliveries, self.min_idle_ms / 1000, error)
            return "retry"

    def _handle_batch(self, entries, *, fresh: bool) -> int:
        n = 0
        for msg_id, fields in entries:
            if self.abort.is_set():
                break
            deliveries = 1 if fresh else self.deliveries(msg_id)
            self.handle(msg_id, fields, deliveries)
            n += 1
        return n

    # ------------------------------------------------------------------ reading
    def recover_own(self) -> int:
        """Entries this consumer name read before but never ACKed (it was killed mid-batch)."""
        total, cursor = 0, "0-0"
        while not self.abort.is_set():
            resp = self.client.xreadgroup(self.group, self.consumer, {self.stream: cursor}, count=self.batch_size)
            entries = resp[0][1] if resp else []
            if not entries:
                break
            total += self._handle_batch(entries, fresh=False)
            last = _text(entries[-1][0])
            if last == cursor:
                break
            cursor = last
        if total:
            logger.info("Recovered %d pending event(s) of consumer '%s'", total, self.consumer)
        self.recovered = True
        return total

    def claim_stale(self) -> int:
        """XAUTOCLAIM entries idle for ``min_idle_ms`` (failed deliveries, dead consumers)."""
        total, cursor = 0, "0-0"
        for _ in range(100):   # bounded: at most 100 batches per round
            resp = self.client.xautoclaim(self.stream, self.group, self.consumer, self.min_idle_ms,
                                          start_id=cursor, count=self.batch_size)
            cursor, entries = _text(resp[0]), resp[1]
            deleted = resp[2] if len(resp) > 2 else []
            if deleted:
                self._count("trimmed", len(deleted))
                logger.error("%d pending event entr(y/ies) trimmed from '%s' before delivery: lost", len(deleted),
                             self.stream)
            total += self._handle_batch(entries, fresh=False)
            if cursor in ("0-0", "0") or self.abort.is_set():
                break
        return total

    def read_new(self) -> int:
        resp = self.client.xreadgroup(self.group, self.consumer, {self.stream: ">"}, count=self.batch_size,
                                      block=self.block_ms)
        entries = resp[0][1] if resp else []
        return self._handle_batch(entries, fresh=True)

    def step(self) -> int:
        """One iteration: own pending (first time), XAUTOCLAIM (when due), new entries, gauges."""
        n = 0
        if not self.recovered:
            n += self.recover_own()
        now = self._clock()
        if now >= self._next_claim:
            self._next_claim = now + self.claim_interval
            n += self.claim_stale()
        n += self.read_new()
        self.last_progress = self._clock()
        if self._clock() >= self._next_gauges:
            self._next_gauges = self._clock() + self.gauge_interval
            self.refresh_gauges()
        return n

    def run(self, stop: threading.Event, *, backoff_initial: float = 0.5, backoff_max: float = 10.0) -> None:
        import redis

        errors = _redis_errors()
        backoff = backoff_initial
        group_ready = False
        while not stop.is_set() and not self.abort.is_set():
            try:
                if not group_ready:
                    self.ensure_group()
                    group_ready = True
                self.step()
                if self.redis_ok is False:
                    logger.info("Redis connection restored")
                self.redis_ok = True
                backoff = backoff_initial
            except redis.ResponseError as e:
                if "NOGROUP" in str(e):          # Redis lost its data (restart without AOF): recreate
                    logger.warning("Consumer group '%s' is gone, recreating it", self.group)
                    group_ready = False
                    self.recovered = False
                    continue
                logger.exception("Redis error")
                stop.wait(backoff)
                backoff = min(backoff * 2, backoff_max)
            except errors as e:
                if self.redis_ok is not False:
                    logger.warning("Redis unavailable (%s), retrying with backoff", type(e).__name__)
                self.redis_ok = False
                stop.wait(backoff)
                backoff = min(backoff * 2, backoff_max)
            except Exception:
                logger.exception("Event consumer loop failed")
                stop.wait(1.0)
        logger.info("Event consumer stopped (acked=%d retry=%d dlq=%d invalid=%d trimmed=%d)",
                    self.counts["acked"], self.counts["retry"], self.counts["dlq"], self.counts["invalid"],
                    self.counts["trimmed"])


def replay_dlq(client, *, stream: str = EVENTS_STREAM, dlq_stream: str = EVENTS_DLQ_STREAM,
               maxlen: int = 10_000, limit: Optional[int] = None) -> int:
    """Move DLQ entries back to ``stream`` (oldest first). Idempotent per event_id downstream: the
    recipients already in ``notification_log`` are not contacted again."""
    from app.messaging.schemas import dlq_original

    moved = 0
    while limit is None or moved < limit:
        count = 100 if limit is None else min(100, limit - moved)
        entries = client.xrange(dlq_stream, min="-", max="+", count=count)   # moved entries are deleted
        if not entries:
            break
        for msg_id, fields in entries:
            pipe = client.pipeline(transaction=True)
            pipe.xadd(stream, dlq_original(fields), maxlen=maxlen, approximate=True)
            pipe.xdel(dlq_stream, msg_id)
            pipe.execute()
            moved += 1
    return moved
