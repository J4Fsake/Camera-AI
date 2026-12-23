"""One ``events`` stream entry → ``events`` row + notifications, idempotently (P2-3).

Per event, in this order:

1. ``EventRepository.upsert`` (``ON CONFLICT (id) DO NOTHING``; ``id`` = event_id), so a redelivery
   never creates a second row nor overwrites the ``notify_status`` of an earlier delivery.
2. Already notified recipients: ``notification_log`` rows with ``status = 'sent'`` for this event,
   plus an in-process LRU of what this process sent (covers a DB outage between two deliveries).
3. ``NotificationService.notify(already_sent=…)`` contacts only the remaining recipients; after each
   recipient its result is written to ``notification_log`` (unique ``(event_id, channel, recipient)``)
   before the next one, so a crash re-sends at most the one recipient that was in flight.
4. ``update notify_status`` (per channel; recipients from earlier deliveries count as sent).

``ProcessResult.ack`` is False while a recipient failed (transient or permanent: the redelivery is
the retry, the DLQ catches what never succeeds) or the row could not be written because of a
transient DB error. A channel that keeps failing does not block or re-send the others: their
recipients are in ``notification_log`` and are skipped on every redelivery.

After all of that (row stored, notifications done) the event is handed to the optional ``describer``
(P5-1, ``app.ai_search.describer``): a non-blocking ``submit`` onto its own queue and thread. It
cannot delay the ACK or fail the delivery (a ``submit`` error is logged and swallowed).

Missing tables (migrations not applied yet) degrade instead of failing: logged once, the alert is
still sent (an alert matters more than its history), dedupe falls back to the in-process LRU, so
without ``notification_log`` a consumer restart between a send and its ACK can send that alert twice.
"""

import logging
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Callable, Optional

from app.core.logging import log_context
from app.core.metrics import EVENTS
from app.services.event_sink import IntrusionEvent, snapshot_abspath

logger = logging.getLogger(__name__)

# PostgREST "relation not in the schema cache" / Postgres undefined_table / undefined_column.
_MISSING_CODES = {"PGRST205", "PGRST204", "42P01", "42703"}


def db_error_kind(exc: BaseException) -> str:
    """``missing`` (table/column not there: migration not applied), ``permanent`` (constraint or bad
    input: retrying cannot help) or ``transient`` (network, timeout, 5xx...)."""
    code = str(getattr(exc, "code", "") or "")
    text = str(exc)
    if code in _MISSING_CODES or "Could not find the table" in text or "does not exist" in text:
        return "missing"
    if code[:2] in ("22", "23"):   # data exception / integrity constraint violation (e.g. camera deleted)
        return "permanent"
    return "transient"


def _short(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"[:300]


@dataclass
class ProcessResult:
    ack: bool
    notify_status: dict = field(default_factory=dict)
    error: Optional[str] = None
    row: str = "stored"          # stored | missing | permanent | transient


class SentCache:
    """Bounded, thread-safe set of ``(event_id, channel, recipient)`` sent by this process."""

    def __init__(self, maxsize: int = 10_000):
        self.maxsize = maxsize
        self._data: OrderedDict = OrderedDict()
        self._lock = threading.Lock()

    def add(self, event_id: str, channel: str, recipient: str) -> None:
        with self._lock:
            self._data[(event_id, channel, recipient)] = None
            self._data.move_to_end((event_id, channel, recipient))
            while len(self._data) > self.maxsize:
                self._data.popitem(last=False)

    def for_event(self, event_id: str) -> set:
        with self._lock:
            return {(c, r) for (e, c, r) in self._data if e == event_id}

    def __len__(self) -> int:
        return len(self._data)


class EventProcessor:
    def __init__(self, *, notifier, accounts, events_repo, log_repo, snapshot_root: str,
                 sent_cache: Optional[SentCache] = None, clock: Callable[[], float] = time.time,
                 describer=None):
        self.notifier = notifier
        self.accounts = accounts
        self.events_repo = events_repo
        self.log_repo = log_repo
        self.snapshot_root = snapshot_root
        self.sent_cache = sent_cache or SentCache()
        self._clock = clock
        self.describer = describer
        self._degraded: set = set()   # tables reported missing (logged once each)

    # ------------------------------------------------------------------ helpers
    def _missing(self, table: str, exc: BaseException) -> None:
        if table not in self._degraded:
            self._degraded.add(table)
            what = ("alerts are still sent, but there is no event history" if table == "events" else
                    "alerts are still sent; duplicates are only suppressed inside this process")
            logger.warning("Table '%s' is not available (%s): %s. Apply the Supabase migrations.",
                           table, _short(exc), what)

    def _store_row(self, event: IntrusionEvent) -> str:
        try:
            self.events_repo.upsert(event.to_row())
            self._degraded.discard("events")
            return "stored"
        except Exception as exc:
            kind = db_error_kind(exc)
            EVENTS.labels("db_error").inc()
            if kind == "missing":
                self._missing("events", exc)
            elif kind == "permanent":
                logger.error("Event row rejected by the database (not retried, alert still sent): %s", _short(exc))
            else:
                logger.warning("Event row not stored, will retry with the next delivery (alert still sent): %s",
                               _short(exc))
            return kind

    def _already_sent(self, event_id: str) -> set:
        done = self.sent_cache.for_event(event_id)
        try:
            done |= self.log_repo.sent(event_id)
            self._degraded.discard("notification_log")
        except Exception as exc:
            if db_error_kind(exc) == "missing":
                self._missing("notification_log", exc)
            else:
                logger.warning("notification_log not readable, using this process's memory only: %s", _short(exc))
        return done

    def _record(self, event: IntrusionEvent, channel: str, recipient: str, status: str, attempts: int,
                error: Optional[str]) -> None:
        if status == "sent":
            self.sent_cache.add(event.id, channel, recipient)
        if "notification_log" in self._degraded:
            return
        row = {
            "event_id": event.id,
            "user_id": event.user_id,
            "channel": channel,
            "recipient": recipient,
            "status": status,
            "attempts": int(attempts),
            "error": (error or None) and str(error)[:500],
        }
        try:
            self.log_repo.record(row)
        except Exception as exc:
            if db_error_kind(exc) == "missing":
                self._missing("notification_log", exc)
            else:
                logger.warning("notification_log row not stored (%s): %s", channel, _short(exc))

    # ------------------------------------------------------------------ main
    def process(self, event: IntrusionEvent, *, touch: Optional[Callable[[], None]] = None) -> ProcessResult:
        """Never raises for DB / sender failures (they are in the result)."""
        with log_context(camera_id=event.camera_id, event_id=event.id):
            row = self._store_row(event)
            done = self._already_sent(event.id)
            accounts = self.accounts.get(event.user_id) if event.user_id else []
            image_path = snapshot_abspath(self.snapshot_root, event.snapshot_path)
            if event.snapshot_path and image_path is None:
                logger.warning("Snapshot %s not found on the shared volume: alert sent without image",
                               event.snapshot_path)
            subject, body = event.message()

            def on_result(channel, recipient, status, attempts, error):
                self._record(event, channel, recipient, status, attempts, error)
                if touch is not None:
                    touch()

            status = self.notifier.notify(accounts, subject, body, image_path, already_sent=done,
                                          on_result=on_result)
            event.notify_status = status

            if row == "stored":
                try:
                    self.events_repo.update_notify_status(event.id, status)
                except Exception as exc:
                    logger.warning("notify_status not stored: %s", _short(exc))

            failing = sorted(c for c, s in status.items() if s.get("status") in ("failed", "partial"))
            errors = "; ".join(f"{c}: {status[c].get('error')}" for c in failing)
            if row == "transient":
                errors = "; ".join(filter(None, [errors, "events row not stored (transient DB error)"]))
            if self.describer is not None and row == "stored":
                try:
                    self.describer.submit(event)     # after the alert: never part of the delivery
                except Exception as exc:
                    logger.warning("Description not queued: %s", _short(exc))
            ack = not failing and row != "transient"
            logger.info("Intrusion event: zones=%s identity=%s notify=%s%s", event.zone_names, event.identity_key,
                        {c: s["status"] for c, s in status.items()}, "" if ack else " (will retry)")
            return ProcessResult(ack=ack, notify_status=status, error=errors or None, row=row)
