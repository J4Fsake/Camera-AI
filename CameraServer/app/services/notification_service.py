import time
import threading
from collections import defaultdict
from queue import Full, Queue

from app.utils.notification import Notification
from app.core.config import GMAIL, APP_PASSWORD, TELEGRAM_BOT_TOKEN
from app.core.metrics import NOTIFICATIONS


class NotificationService:
    def __init__(self, notifcation_accounts, cooldown_seconds=10):
        self.notificator = Notification(
            gmail_user=GMAIL,
            gmail_app_password=APP_PASSWORD,
            telegram_token=TELEGRAM_BOT_TOKEN
        )

        self.gmail_list, self.sms_list, self.telegram_list = self._group_type_of_account(
            notifcation_accounts
        )

        # Anti-spam
        self.cooldown_seconds = cooldown_seconds
        self._last_sent = {}

        # Async queue
        self._queue = Queue(maxsize=50)
        self._worker = threading.Thread(target=self._worker_loop, daemon=True)
        self._worker.start()

    # --------------------------------------------------
    def intrusion_warning(self, message, image_path, key="global"):
        """Non-blocking push vào queue"""
        now = time.time()

        last = self._last_sent.get(key, 0)
        if now - last < self.cooldown_seconds:
            return

        self._last_sent[key] = now

        try:
            self._queue.put_nowait((message, image_path))
        except:
            NOTIFICATIONS.labels("queue", "dropped").inc()

    def stop(self):
        """End the sender thread (recorder stopped). Messages still queued are dropped."""
        while True:
            try:
                self._queue.put_nowait(None)
                return
            except Full:
                try:
                    self._queue.get_nowait()
                except Exception:
                    pass

    # --------------------------------------------------
    def _worker_loop(self):
        while True:
            try:
                item = self._queue.get()
            except:
                continue
            if item is None:
                return
            message, image_path = item

            if self.gmail_list:
                try:
                    self.notificator.send_email_image(
                        self.gmail_list,
                        'INTRUSION WARNING',
                        message,
                        image_path
                    )
                    NOTIFICATIONS.labels("gmail", "ok").inc()
                except:
                    NOTIFICATIONS.labels("gmail", "error").inc()

            if self.telegram_list:
                try:
                    self.notificator.send_telegram_image(
                        self.telegram_list,
                        image_path,
                        message
                    )
                    NOTIFICATIONS.labels("telegram", "ok").inc()
                except:
                    NOTIFICATIONS.labels("telegram", "error").inc()

    # --------------------------------------------------
    def _group_type_of_account(self, list_accounts):
        grouped = defaultdict(list)

        for item in list_accounts:
            grouped[item["type"]].append(item["value"])

        return (
            grouped.get("gmail", []),
            grouped.get("sms", []),
            grouped.get("telegram", [])
        )
