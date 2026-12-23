"""Cost controls for Claude calls (P5-1): sliding-window rate limit and a daily USD budget.

* :class:`RateLimiter` — at most ``limit`` events per ``window`` seconds per key (per user for search,
  one key for the whole description step). In-process: one consumer / API worker each enforce it for
  themselves, which only matters when scaled out (the budget below is shared).
* :class:`UsageLedger` — spend per ``(UTC day, user, kind)``. Every call is added to the ``ai_usage``
  table (atomic RPC), so several processes share one budget; a process re-reads the total at most every
  ``refresh_seconds`` and adds what it spent since, so concurrent consumers can overshoot the budget by
  at most (their number x ``refresh_seconds`` of spend + one call each). When the table is missing
  (migration not applied) it falls back to in-process totals, logged once.
"""

import logging
import threading
import time
from collections import deque
from datetime import datetime, timezone
from typing import Callable

logger = logging.getLogger(__name__)


def cost_usd(input_tokens: int, output_tokens: int, price_in_per_mtok: float, price_out_per_mtok: float) -> float:
    return (input_tokens * price_in_per_mtok + output_tokens * price_out_per_mtok) / 1_000_000


class RateLimiter:
    def __init__(self, limit: int, window_seconds: float = 60.0, clock: Callable[[], float] = time.monotonic):
        self.limit = int(limit)
        self.window = float(window_seconds)
        self._clock = clock
        self._hits: dict = {}
        self._lock = threading.Lock()

    def allow(self, key: str = "") -> bool:
        """Record a hit and return True if it is within the limit; a refused call is not recorded."""
        now = self._clock()
        with self._lock:
            hits = self._hits.setdefault(key, deque())
            while hits and now - hits[0] >= self.window:
                hits.popleft()
            if len(hits) >= self.limit:
                return False
            hits.append(now)
            if len(self._hits) > 1024:   # idle keys (users) are dropped, memory stays bounded
                for k in [k for k, h in self._hits.items() if not h or now - h[-1] >= self.window]:
                    del self._hits[k]
            return True


class _Entry:
    __slots__ = ("base", "delta", "loaded_at")

    def __init__(self):
        self.base = 0.0         # what the table said at ``loaded_at`` (includes everything flushed before)
        self.delta = 0.0        # spent here since then, not (yet) confirmed by a re-read
        self.loaded_at = float("-inf")


class UsageLedger:
    def __init__(self, repo=None, *, refresh_seconds: float = 60.0, clock: Callable[[], float] = time.monotonic,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        self._repo = repo
        self.refresh_seconds = float(refresh_seconds)
        self._clock = clock
        self._now = now
        self._entries: dict = {}
        self._lock = threading.Lock()
        self._warned = False

    @property
    def repo(self):
        if self._repo is None:
            from app.database.repositories.ai_usage_repository import AiUsageRepository

            self._repo = AiUsageRepository
        return self._repo

    def today(self) -> str:
        return self._now().astimezone(timezone.utc).date().isoformat()

    def _warn(self, exc: BaseException) -> None:
        if not self._warned:
            self._warned = True
            logger.warning("ai_usage table not usable (%s: %s): budgets are enforced per process only. "
                           "Apply the P5-1 Supabase migration.", type(exc).__name__, str(exc)[:200])

    def spent(self, user_id: str, kind: str) -> float:
        day = self.today()
        key = (day, user_id, kind)
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                entry = self._entries[key] = _Entry()
                for old in [k for k in self._entries if k[0] != day]:   # yesterday's entries
                    del self._entries[old]
            stale = self._clock() - entry.loaded_at >= self.refresh_seconds
        if stale:
            try:
                total = float(self.repo.spent(day, user_id, kind))
            except Exception as exc:
                self._warn(exc)
                with self._lock:
                    entry.loaded_at = self._clock()      # do not retry on every call
            else:
                with self._lock:
                    entry.base, entry.delta, entry.loaded_at = total, 0.0, self._clock()
        with self._lock:
            return entry.base + entry.delta

    def allows(self, user_id: str, kind: str, budget_usd: float) -> bool:
        return self.spent(user_id, kind) < budget_usd

    def charge(self, user_id: str, kind: str, input_tokens: int, output_tokens: int, cost: float) -> None:
        day = self.today()
        key = (day, user_id, kind)
        with self._lock:
            entry = self._entries.setdefault(key, _Entry())
            entry.delta += cost
        try:
            self.repo.add(day, user_id, kind, 1, input_tokens, output_tokens, cost)
        except Exception as exc:
            self._warn(exc)
