"""Asynchronous AI description of an event's snapshot (P5-1), run by the event consumer.

``EventProcessor.process`` has already stored the ``events`` row and sent the notifications when it calls
:meth:`EventDescriber.submit`, which only puts the event on a bounded queue (never blocks, never raises).
One daemon thread then, per event and in this order, stops at the first failing gate:

1. master switch (``AI_DESCRIBE_ENABLED`` + ``ANTHROPIC_API_KEY``),
2. **opt-in of the camera** (``cameras.ai_descriptions_enabled``; a lookup error counts as "no"),
3. the event has a snapshot on the shared volume and does not have a description yet,
4. the owner's daily budget (``AI_DESCRIBE_DAILY_BUDGET_USD``) and the rate limit,
5. only now the snapshot is cropped to the person and sent to Claude; tokens and cost are counted,
   the result goes to ``events.ai_description``.

Whatever happens in the thread (Claude down, budget used up, bad reply) is a metric and a log line:
alerting never waits for it and never fails because of it.
"""

import logging
import queue
import threading
import time
from collections import OrderedDict
from datetime import datetime, timezone
from typing import Callable, Optional

from app.ai_search.gateway import ClaudeGateway, LlmError
from app.ai_search.usage import RateLimiter, UsageLedger, cost_usd
from app.core.logging import log_context
from app.core.metrics import AI_COST_USD, AI_QUEUE_DEPTH, AI_REQUESTS, AI_SECONDS, AI_TOKENS
from app.services.event_sink import IntrusionEvent, snapshot_abspath

logger = logging.getLogger(__name__)

KIND = "describe"
DESCRIPTION_VERSION = 1
_FIELD_MAX = 200


def crop_person(path: str, bbox, max_side: int = 512, pad: float = 0.15) -> Optional[bytes]:
    """JPEG of the person's box (padded by ``pad``, clamped to the frame, longest side <= ``max_side``).
    No/tiny box → the whole frame. ``None`` if the file cannot be read."""
    import cv2

    image = cv2.imread(path)
    if image is None:
        return None
    h, w = image.shape[:2]
    if bbox is not None and len(bbox) == 4:
        x1, y1, x2, y2 = (float(v) for v in bbox)
        bw, bh = x2 - x1, y2 - y1
        if bw >= 8 and bh >= 8:
            x1, x2 = max(0, int(x1 - pad * bw)), min(w, int(x2 + pad * bw))
            y1, y2 = max(0, int(y1 - pad * bh)), min(h, int(y2 + pad * bh))
            if x2 - x1 >= 8 and y2 - y1 >= 8:
                image = image[y1:y2, x1:x2]
    h, w = image.shape[:2]
    scale = max_side / max(h, w)
    if scale < 1:
        image = cv2.resize(image, (max(1, int(w * scale)), max(1, int(h * scale))), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 80])
    return buf.tobytes() if ok else None


def _clean(value, limit: int = _FIELD_MAX) -> str:
    return " ".join(str(value or "").split())[:limit]


def normalize_description(data: dict, model: str, now: Optional[datetime] = None) -> dict:
    """The JSON stored in ``events.ai_description`` (and indexed by the ``ai_search`` tsvector)."""
    visible = bool(data.get("person_visible", True))
    out = {"person_visible": visible, "clothing": "", "carrying": "", "action": "", "description": ""}
    if visible:
        for key in ("clothing", "carrying", "action", "description"):
            out[key] = _clean(data.get(key))
    out["model"] = model
    out["version"] = DESCRIPTION_VERSION
    out["described_at"] = (now or datetime.now(timezone.utc)).isoformat()
    return out


class OptInCache:
    """``camera_id → opted in``, refreshed after ``ttl`` seconds. A failing lookup is *not* cached as
    "yes" and returns False: when in doubt nothing is sent to Claude."""

    def __init__(self, repo=None, ttl: float = 30.0, clock: Callable[[], float] = time.monotonic):
        self._repo = repo
        self.ttl = float(ttl)
        self._clock = clock
        self._data: dict = {}
        self._lock = threading.Lock()

    @property
    def repo(self):
        if self._repo is None:
            from app.database.repositories.camera_repository import CameraRepository

            self._repo = CameraRepository
        return self._repo

    def enabled(self, camera_id: str) -> bool:
        now = self._clock()
        with self._lock:
            hit = self._data.get(camera_id)
            if hit is not None and now - hit[1] < self.ttl:
                return hit[0]
        try:
            value = bool(self.repo.get_ai_descriptions_enabled(camera_id))
        except Exception as exc:
            logger.warning("Opt-in of camera %s not readable (%s): treated as not opted in (is the P5-1 migration "
                           "applied?)", camera_id, type(exc).__name__)
            return False
        with self._lock:
            if len(self._data) > 1000:
                self._data.clear()
            self._data[camera_id] = (value, now)
        return value


class EventDescriber:
    def __init__(self, cfg, *, gateway: Optional[ClaudeGateway] = None, opt_in: Optional[OptInCache] = None,
                 events_repo=None, ledger: Optional[UsageLedger] = None, limiter: Optional[RateLimiter] = None,
                 snapshot_root: Optional[str] = None):
        self.cfg = cfg
        self.gateway = gateway or ClaudeGateway(cfg)
        self.opt_in = opt_in or OptInCache(ttl=cfg.ai_opt_in_cache_seconds)
        if events_repo is None:
            from app.database.repositories.event_repository import EventRepository as events_repo
        self.events_repo = events_repo
        self.ledger = ledger or UsageLedger()
        self.limiter = limiter or RateLimiter(cfg.ai_describe_max_per_minute)
        self.snapshot_root = snapshot_root if snapshot_root is not None else str(cfg.saved_images_path)
        self._queue: "queue.Queue[IntrusionEvent]" = queue.Queue(maxsize=cfg.ai_describe_queue_size)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="event-describer", daemon=True)
        self._seen: "OrderedDict[str, None]" = OrderedDict()   # event ids already queued (redeliveries)
        self._seen_lock = threading.Lock()

    @property
    def enabled(self) -> bool:
        return bool(self.cfg.ai_describe_enabled and self.gateway.configured)

    # ------------------------------------------------------------------ producer side
    def start(self) -> None:
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout)

    def submit(self, event: IntrusionEvent) -> bool:
        """Queue the event for description. Non-blocking; False when it was skipped or the queue is full."""
        if not self.enabled:
            return False
        with self._seen_lock:
            if event.id in self._seen:
                return False
            self._seen[event.id] = None
            while len(self._seen) > 5000:
                self._seen.popitem(last=False)
        try:
            self._queue.put_nowait(event)
        except queue.Full:
            AI_REQUESTS.labels(KIND, "dropped").inc()
            logger.warning("Description queue full: event %s not described", event.id)
            return False
        AI_QUEUE_DEPTH.set(self._queue.qsize())
        return True

    # ------------------------------------------------------------------ worker
    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                event = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue
            AI_QUEUE_DEPTH.set(self._queue.qsize())
            try:
                self.describe(event)
            except Exception:
                AI_REQUESTS.labels(KIND, "error").inc()
                logger.exception("Description of event %s failed", event.id)

    def describe(self, event: IntrusionEvent) -> str:
        """Run the gates and, if all pass, the Claude call. Returns the outcome label (also a metric)."""
        outcome = self._describe(event)
        AI_REQUESTS.labels(KIND, outcome).inc()
        return outcome

    def _describe(self, event: IntrusionEvent) -> str:
        with log_context(camera_id=event.camera_id, event_id=event.id):
            if not self.enabled:
                return "skipped_off"
            # Privacy gate: nothing below this line runs (no file read, no request) for a camera that did not opt in.
            if not self.opt_in.enabled(event.camera_id):
                return "skipped_optout"
            path = snapshot_abspath(self.snapshot_root, event.snapshot_path)
            if path is None or not event.user_id:
                return "skipped_nosnapshot"
            try:
                state = self.events_repo.get_ai_state(event.id)
            except Exception as exc:
                logger.warning("Event row not readable, not describing (%s)", type(exc).__name__)
                return "skipped_norow"
            if state is None:
                return "skipped_norow"
            if state["has_description"]:
                return "skipped_exists"
            if not self.ledger.allows(event.user_id, KIND, self.cfg.ai_describe_daily_budget_usd):
                logger.info("Daily description budget of the camera owner is used up: event not described")
                return "skipped_budget"
            if not self.limiter.allow(KIND):
                return "skipped_rate"
            jpeg = crop_person(path, event.bbox, self.cfg.ai_describe_image_max_side)
            if jpeg is None:
                return "skipped_nosnapshot"

            started = time.perf_counter()
            try:
                result = self.gateway.describe_person(jpeg)
            except LlmError as exc:
                self._account(event, exc.usage, started)
                logger.warning("Description failed (%s): %s", exc.kind, exc.detail)
                return exc.kind
            usage = self._account(event, result.usage, started)
            description = normalize_description(result.data, result.model)
            try:
                self.events_repo.set_ai_description(event.id, description)
            except Exception as exc:
                logger.warning("Description not stored (%s: %s)", type(exc).__name__, str(exc)[:200])
                return "error"
            logger.info("Event described (model %s, %d in / %d out tokens)", result.model,
                        usage.input_tokens if usage else 0, usage.output_tokens if usage else 0)
            return "ok"

    def _account(self, event, usage, started: float):
        AI_SECONDS.labels(KIND).observe(time.perf_counter() - started)
        if usage is None:
            return None
        cost = cost_usd(usage.input_tokens, usage.output_tokens, self.cfg.ai_describe_price_in_per_mtok,
                        self.cfg.ai_describe_price_out_per_mtok)
        AI_TOKENS.labels(KIND, "input").inc(usage.input_tokens)
        AI_TOKENS.labels(KIND, "output").inc(usage.output_tokens)
        AI_COST_USD.labels(KIND).inc(cost)
        self.ledger.charge(event.user_id, KIND, usage.input_tokens, usage.output_tokens, cost)
        return usage
