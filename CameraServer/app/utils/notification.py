"""Notification channel senders (one recipient per call, no retry: see ``NotificationService``).

A sender raises on failure. ``PermanentNotifyError`` means retrying cannot help (bad recipient,
rejected credentials, missing image); any other exception is treated as transient (network, SMTP
connection closed, HTTP 5xx / 429) and retried by the caller.

Error messages are passed through ``redact`` before they leave a sender: the Telegram bot token is
part of the request URL, and ``requests`` exceptions quote that URL.
"""

import logging
import os
import smtplib
import threading
from typing import Callable, Iterable, Optional

import requests

logger = logging.getLogger(__name__)


class PermanentNotifyError(Exception):
    """Delivery failed in a way a retry cannot fix."""


class SenderNotConfigured(PermanentNotifyError):
    """The server has no credentials for this channel."""


def redact(text: str, secrets: Iterable[Optional[str]]) -> str:
    for secret in secrets:
        if secret:
            text = text.replace(secret, "***")
    return text


def mask_recipient(value: str) -> str:
    """``alice@example.com`` → ``al***@example.com``; ``123456789`` → ``12***89`` (for logs)."""
    value = str(value)
    if "@" in value:
        local, _, domain = value.partition("@")
        return f"{local[:2]}***@{domain}"
    return f"{value[:2]}***{value[-2:]}" if len(value) > 4 else "***"


class GmailSender:
    """SMTP via yagmail, created lazily on the sender thread (never at recorder start).

    Gmail drops idle SMTP sessions. yagmail then either raises (``SMTPServerDisconnected``, socket
    errors) or, after its own short reconnect loop, returns ``False`` from ``send``. Both count as a
    transient failure: the client is closed and dropped, and the caller's retry builds a fresh one."""

    channel = "gmail"

    def __init__(self, user: Optional[str], app_password: Optional[str], *,
                 timeout: float = 15.0, smtp_factory: Optional[Callable] = None):
        self._user = user
        self._password = app_password
        self._timeout = timeout
        self._factory = smtp_factory
        self._smtp = None
        self._lock = threading.Lock()

    @property
    def configured(self) -> bool:
        return bool(self._user and self._password)

    def _client(self):
        if self._smtp is None:
            factory = self._factory
            if factory is None:
                import yagmail

                factory = yagmail.SMTP
            self._smtp = factory(self._user, self._password, timeout=self._timeout)
        return self._smtp

    def _reset(self):
        smtp, self._smtp = self._smtp, None
        if smtp is not None:
            try:
                smtp.close()
            except Exception:
                pass

    def send(self, recipient: str, subject: str, body: str, image_path: Optional[str] = None) -> None:
        if not self.configured:
            raise SenderNotConfigured("Gmail sender is not configured (GMAIL_USER / GMAIL_APP_PASSWORD)")
        contents = [body]
        if image_path:
            if not os.path.exists(image_path):
                raise PermanentNotifyError(f"snapshot not found: {os.path.basename(image_path)}")
            contents.append(image_path)
        with self._lock:
            try:
                result = self._client().send(to=recipient, subject=subject, contents=contents)
            except smtplib.SMTPAuthenticationError as exc:
                self._reset()
                raise PermanentNotifyError(f"SMTP authentication failed ({exc.smtp_code})") from None
            except smtplib.SMTPRecipientsRefused:
                raise PermanentNotifyError("recipient refused by the SMTP server") from None
            except Exception as exc:
                # Stale/closed connection, timeout, DNS...: drop the connection, the retry reconnects.
                self._reset()
                raise RuntimeError(redact(f"{type(exc).__name__}: {exc}", [self._password])) from None
            if result is False:   # yagmail gave up after SMTPServerDisconnected
                self._reset()
                raise RuntimeError("SMTPServerDisconnected: connection closed by the server")

    def close(self):
        with self._lock:
            self._reset()


class TelegramSender:
    channel = "telegram"

    def __init__(self, bot_token: Optional[str], *, timeout: float = 15.0, session=None):
        self._token = bot_token
        self._timeout = timeout
        self._http = session or requests

    @property
    def configured(self) -> bool:
        return bool(self._token)

    def send(self, recipient: str, subject: str, body: str, image_path: Optional[str] = None) -> None:
        if not self.configured:
            raise SenderNotConfigured("Telegram sender is not configured (TELEGRAM_BOT_TOKEN)")
        base = f"https://api.telegram.org/bot{self._token}"
        text = f"{subject}\n{body}" if subject else body
        try:
            if image_path:
                if not os.path.exists(image_path):
                    raise PermanentNotifyError(f"snapshot not found: {os.path.basename(image_path)}")
                with open(image_path, "rb") as photo:
                    r = self._http.post(f"{base}/sendPhoto", data={"chat_id": recipient, "caption": text[:1024]},
                                        files={"photo": photo}, timeout=self._timeout)
            else:
                r = self._http.post(f"{base}/sendMessage", data={"chat_id": recipient, "text": text},
                                    timeout=self._timeout)
        except PermanentNotifyError:
            raise
        except Exception as exc:
            raise RuntimeError(redact(f"{type(exc).__name__}: {exc}", [self._token])) from None

        if r.status_code == 200:
            return
        try:
            description = str(r.json().get("description", ""))[:200]
        except Exception:
            description = ""
        message = redact(f"Telegram HTTP {r.status_code} {description}".strip(), [self._token])
        if r.status_code == 429 or r.status_code >= 500:
            raise RuntimeError(message)   # rate limited / server side: retry
        raise PermanentNotifyError(message)  # 400 chat not found, 401 bad token, 403 bot blocked...

    def close(self):
        pass
