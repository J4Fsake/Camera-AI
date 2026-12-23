"""Per-user cache of ``notification_accounts`` rows (BUG-4).

Recorders ask for the accounts of the camera owner each time they notify, so an account added or
removed on the website applies within ``ttl`` seconds, or at once after
``POST /notification-accounts/refresh`` (``invalidate``). If Supabase is unreachable the last known
list is kept (an outage must not silence alerts); with nothing cached the result is empty.
"""

import logging
import threading
import time
from typing import Callable, Optional

from app.core.config import settings

logger = logging.getLogger(__name__)


def _default_loader(user_id: str) -> list:
    from app.database.repositories.notification_account_repository import NotificationAccountRepository

    return NotificationAccountRepository.get_by_user_id(user_id)


class NotificationAccountCache:
    MAX_USERS = 10_000

    def __init__(self, loader: Optional[Callable[[str], list]] = None, ttl: Optional[float] = None,
                 clock: Callable[[], float] = time.monotonic):
        self._loader = loader or _default_loader
        self.ttl = float(settings.notification_accounts_cache_ttl_seconds if ttl is None else ttl)
        self._clock = clock
        self._data: dict = {}           # user_id -> (accounts, expires_at)
        self._lock = threading.Lock()

    def get(self, user_id: str) -> list:
        now = self._clock()
        with self._lock:
            hit = self._data.get(user_id)
        if hit is not None and hit[1] > now:
            return hit[0]
        try:
            accounts = [
                {"type": str(a.get("type")), "value": str(a.get("value"))}
                for a in (self._loader(user_id) or []) if a.get("type") and a.get("value")
            ]
        except Exception as exc:
            if hit is not None:
                logger.warning("Cannot reload notification accounts (keeping %d cached): %s", len(hit[0]), exc)
                return hit[0]
            logger.warning("Cannot load notification accounts: %s", exc)
            return []
        with self._lock:
            if len(self._data) >= self.MAX_USERS:
                self._data.clear()
            self._data[user_id] = (accounts, now + self.ttl)
        return accounts

    def invalidate(self, user_id: str) -> None:
        """Next ``get`` reloads from the DB (the old list stays only as the outage fallback)."""
        with self._lock:
            hit = self._data.get(user_id)
            if hit is not None:
                self._data[user_id] = (hit[0], float("-inf"))


account_cache = NotificationAccountCache()
