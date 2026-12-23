"""Deliver one alert to every notification account of a user, with bounded retries (BUG-7, OPS-7).

``NotificationService.notify`` is blocking: it runs on the event sink's thread, never on the camera
worker. Each (channel, recipient) is retried on its own with exponential backoff (tenacity), so a
recipient that already got the message is not sent it again. Waits use ``stop_event.wait``: stopping
the recorder interrupts the backoff and abandons the remaining attempts.

The result is the event's ``notify_status``::

    {"gmail": {"status": "sent", "sent": 2, "failed": 0, "attempts": 3, "error": null}, ...}

``status``: ``sent`` (every recipient), ``partial``, ``failed`` (none; ``error`` = last error) or
``skipped`` (server has no credentials for the channel, or the channel is not supported).

Idempotent redelivery (P2-3 event consumer): ``already_sent`` = ``{(channel, recipient)}`` that got
this alert in an earlier delivery; they are counted as sent (``already_sent`` in the channel's
status) and not contacted again. ``on_result(channel, recipient, status, attempts, error)`` is called
right after each recipient (``sent`` | ``failed`` | ``skipped``) so the caller can record it before the
next one.
"""

import logging
import threading
from collections import defaultdict
from typing import Callable, Collection, Dict, Optional, Tuple

from tenacity import (
    Retrying,
    retry_if_not_exception_type,
    stop_after_attempt,
    stop_when_event_set,
    wait_exponential,
)

from app.core.config import settings
from app.core.metrics import NOTIFICATIONS
from app.utils.notification import (
    GmailSender,
    PermanentNotifyError,
    SenderNotConfigured,
    TelegramSender,
    mask_recipient,
)

logger = logging.getLogger(__name__)

SUPPORTED_CHANNELS = ("gmail", "telegram")


class DeliveryAborted(PermanentNotifyError):
    """The recorder is stopping."""


def default_senders() -> Dict[str, object]:
    timeout = settings.notify_timeout_seconds
    return {
        "gmail": GmailSender(settings.gmail_user, settings.gmail_app_password, timeout=timeout),
        "telegram": TelegramSender(settings.telegram_bot_token, timeout=timeout),
    }


class NotificationService:
    def __init__(self, senders: Optional[Dict[str, object]] = None, *,
                 attempts: Optional[int] = None,
                 initial_wait: Optional[float] = None,
                 max_wait: Optional[float] = None,
                 stop_event: Optional[threading.Event] = None,
                 sleep: Optional[Callable[[float], object]] = None):
        self.senders = senders if senders is not None else default_senders()
        self.attempts = int(attempts if attempts is not None else settings.notify_retry_attempts)
        self.initial_wait = float(initial_wait if initial_wait is not None else settings.notify_retry_initial_seconds)
        self.max_wait = float(max_wait if max_wait is not None else settings.notify_retry_max_wait_seconds)
        self._stop = stop_event or threading.Event()
        self._sleep = sleep or self._stop.wait

    # --------------------------------------------------
    def notify(self, accounts: list, subject: str, body: str, image_path: Optional[str] = None, *,
               already_sent: Optional[Collection[Tuple[str, str]]] = None,
               on_result: Optional[Callable[[str, str, str, int, Optional[str]], None]] = None) -> dict:
        grouped = defaultdict(dict)   # channel -> {recipient: None}: ordered, one delivery per recipient
        for account in accounts:
            grouped[account["type"]][account["value"]] = None
        done = set(already_sent or ())

        def report(channel, recipient, status, attempts, error):
            if on_result is None:
                return
            try:
                on_result(channel, recipient, status, attempts, error)
            except Exception:
                logger.exception("notification result callback failed")

        status = {}
        for channel, recipients in grouped.items():
            sender = self.senders.get(channel) if channel in SUPPORTED_CHANNELS else None
            if sender is None or not getattr(sender, "configured", True):
                reason = "channel not supported" if sender is None else "sender not configured on the server"
                NOTIFICATIONS.labels(channel, "skipped").inc(len(recipients))
                status[channel] = {"status": "skipped", "sent": 0, "failed": 0, "attempts": 0, "error": reason}
                for recipient in recipients:
                    report(channel, recipient, "skipped", 0, reason)
                continue

            sent = failed = attempts = previously = 0
            last_error = None
            for recipient in recipients:
                if (channel, recipient) in done:
                    sent += 1
                    previously += 1
                    continue
                ok, n, error = self._deliver(channel, sender, recipient, subject, body, image_path)
                attempts += n
                if ok:
                    sent += 1
                else:
                    failed += 1
                    last_error = error
                report(channel, recipient, "sent" if ok else "failed", n, error)
            status[channel] = {
                "status": "sent" if failed == 0 else ("failed" if sent == 0 else "partial"),
                "sent": sent, "failed": failed, "attempts": attempts, "error": last_error,
            }
            if previously:
                status[channel]["already_sent"] = previously
        return status

    def _deliver(self, channel, sender, recipient, subject, body, image_path):
        """Returns ``(ok, attempts, last_error)``. Never raises."""
        who = mask_recipient(recipient)
        attempts = 0

        def before_sleep(retry_state):
            exc = retry_state.outcome.exception()
            NOTIFICATIONS.labels(channel, "retry").inc()
            logger.warning("%s to %s failed (attempt %d/%d), retrying in %.0f s: %s", channel, who,
                           retry_state.attempt_number, self.attempts, retry_state.upcoming_sleep, exc)

        retrying = Retrying(
            stop=stop_after_attempt(self.attempts) | stop_when_event_set(self._stop),
            wait=wait_exponential(multiplier=self.initial_wait, max=self.max_wait),
            retry=retry_if_not_exception_type(PermanentNotifyError),
            sleep=self._sleep,
            before_sleep=before_sleep,
            reraise=True,
        )
        try:
            for attempt in retrying:
                with attempt:
                    if self._stop.is_set():
                        raise DeliveryAborted("aborted: recorder stopped")
                    attempts += 1
                    sender.send(recipient, subject, body, image_path)
        except SenderNotConfigured as exc:
            NOTIFICATIONS.labels(channel, "skipped").inc()
            return False, attempts, str(exc)
        except Exception as exc:
            NOTIFICATIONS.labels(channel, "error").inc()
            error = f"{exc}"[:300]
            logger.error("%s to %s failed after %d attempt(s): %s", channel, who, attempts, error)
            return False, attempts, error
        NOTIFICATIONS.labels(channel, "ok").inc()
        logger.info("%s alert sent to %s (attempt %d)", channel, who, attempts)
        return True, attempts, None

    def close(self):
        for sender in self.senders.values():
            try:
                sender.close()
            except Exception:
                pass
