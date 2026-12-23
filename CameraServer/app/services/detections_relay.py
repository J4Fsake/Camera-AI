"""Overlay relay (P2-4): Redis stream ``detections:<camera_id>`` → browser websocket.

One relay per API process, one ``serve`` call per open websocket. Each connection has its own cursor
(``XREAD BLOCK`` on its own Redis connection) and is **latest-only**: the reader keeps only the newest
entry in a one-slot mailbox and the sender always takes what is in the slot, so a slow viewer skips
entries (counted in ``detections_ws_skipped_total``) instead of queueing them. Nothing is buffered per
viewer and a viewer never slows the reader of another one.

Messages to the browser (JSON text frames, ``type`` first):

* ``{"type": "hello", "camera_id", "v": 1, "overlay": bool}`` right after accept (``overlay`` false
  when the server has no Redis: the connection then only stays open, nothing else is sent);
* ``{"type": "detections", "id": <stream id>, "ts", "w", "h", "seq", "detect", "fps", "tracks": [...],
  "age_ms": <server now - ts>}`` — the ``detections`` schema of :mod:`app.messaging.schemas` plus the age;
* ``{"type": "status", "redis": bool}`` when Redis becomes unreachable / reachable again;
* ``{"type": "ping", "t": <server time>}`` after every empty ``XREAD`` wait (worker stopped or camera
  without AI): keeps proxies from closing an idle socket and tells the client the relay is alive.

The relay works without the worker (it just waits) and without Redis (it retries with backoff and
reports ``status``); the video never depends on it.
"""

import asyncio
import json
import logging
import time
from typing import Callable, Optional

from app.core.metrics import DETECTIONS_WS_CLIENTS, DETECTIONS_WS_SENT, DETECTIONS_WS_SKIPPED
from app.messaging.schemas import SCHEMA_VERSION, MessageError, decode_detections, detections_stream

logger = logging.getLogger(__name__)


def _text(value) -> str:
    return value.decode("utf-8") if isinstance(value, (bytes, bytearray)) else str(value)


def _dumps(msg: dict) -> str:
    return json.dumps(msg, separators=(",", ":"), ensure_ascii=False)


def _redis_errors():
    import redis

    return (redis.RedisError, OSError)


class _Mailbox:
    """One-slot latest-only mailbox between the reader and the sender of one connection."""

    def __init__(self, camera_id: str):
        self.camera_id = camera_id
        self.msg: Optional[dict] = None
        self.event = asyncio.Event()

    def put(self, msg: dict) -> None:
        if self.msg is not None and self.msg.get("type") == "detections":
            DETECTIONS_WS_SKIPPED.labels(self.camera_id).inc()
        self.msg = msg
        self.event.set()

    def put_if_empty(self, msg: dict) -> None:
        if self.msg is None:
            self.put(msg)

    async def take(self) -> dict:
        while self.msg is None:
            self.event.clear()
            await self.event.wait()
        msg, self.msg = self.msg, None
        return msg


class DetectionsRelay:
    """``client`` is a ``redis.asyncio`` client (or fakeredis' async one)."""

    def __init__(self, client, *, block_ms: int = 5000, read_count: int = 50,
                 backoff_initial: float = 0.5, backoff_max: float = 5.0,
                 clock: Callable[[], float] = time.time):
        self.client = client
        self.block_ms = int(block_ms)
        self.read_count = int(read_count)
        self.backoff_initial = backoff_initial
        self.backoff_max = backoff_max
        self.clock = clock

    async def aclose(self) -> None:
        close = getattr(self.client, "aclose", None) or getattr(self.client, "close", None)
        if close is not None:
            try:
                await close()
            except Exception:  # shutting down anyway
                pass

    # ------------------------------------------------------------------ one websocket
    async def serve(self, websocket, camera_id: str) -> None:
        """Relay until the client disconnects (or sending fails). ``websocket`` is already accepted."""
        box = _Mailbox(camera_id)
        box.put({"type": "hello", "camera_id": camera_id, "v": SCHEMA_VERSION, "overlay": True})
        DETECTIONS_WS_CLIENTS.labels(camera_id).inc()
        try:
            await _run_until_first_done(
                self._reader(camera_id, box),
                _sender(websocket, box),
                _receiver(websocket),
            )
        finally:
            DETECTIONS_WS_CLIENTS.labels(camera_id).dec()

    async def _reader(self, camera_id: str, box: _Mailbox) -> None:
        stream = detections_stream(camera_id)
        last_id: Optional[str] = None
        redis_ok: Optional[bool] = None
        delay = self.backoff_initial
        while True:
            try:
                if last_id is None:
                    # Start at the newest entry (sent at once, the client judges its age), then follow it.
                    newest = await self.client.xrevrange(stream, count=1)
                    entries = list(newest or [])
                    last_id = _text(entries[0][0]) if entries else "0-0"
                else:
                    resp = await self.client.xread({stream: last_id}, block=self.block_ms, count=self.read_count)
                    entries = resp[0][1] if resp else []
                    if len(entries) >= self.read_count:
                        # Far behind (burst or long stall): jump to the newest entry.
                        newest = await self.client.xrevrange(stream, count=1)
                        if newest:
                            DETECTIONS_WS_SKIPPED.labels(camera_id).inc(len(entries))
                            entries = newest
            except asyncio.CancelledError:
                raise
            except _redis_errors() as e:
                if redis_ok is not False:
                    logger.warning("Overlay relay camera=%s: Redis unavailable (%s), retrying", camera_id,
                                   type(e).__name__)
                    box.put({"type": "status", "redis": False})
                redis_ok = False
                await asyncio.sleep(delay)
                delay = min(delay * 2, self.backoff_max)
                continue
            if redis_ok is False:
                logger.info("Overlay relay camera=%s: Redis reachable again", camera_id)
                box.put({"type": "status", "redis": True})
            redis_ok = True
            delay = self.backoff_initial
            if not entries:
                box.put_if_empty({"type": "ping", "t": round(self.clock(), 3)})
                continue
            entry_id, fields = entries[-1]
            last_id = _text(entry_id)
            try:
                msg = decode_detections(fields)
            except MessageError as e:
                logger.debug("Overlay relay camera=%s: skipping bad entry %s: %s", camera_id, last_id, e)
                continue
            msg = {"type": "detections", "id": last_id, **msg,
                   "age_ms": int(round((self.clock() - msg["ts"]) * 1000))}
            box.put(msg)


async def _sender(websocket, box: _Mailbox) -> None:
    while True:
        msg = await box.take()
        await websocket.send_text(_dumps(msg))
        if msg.get("type") == "detections":
            DETECTIONS_WS_SENT.labels(box.camera_id).inc()


async def _receiver(websocket) -> None:
    """Returns when the client goes away. Client messages are ignored (reserved)."""
    while True:
        message = await websocket.receive()
        if message.get("type") == "websocket.disconnect":
            return


async def _run_until_first_done(*coros) -> None:
    tasks = [asyncio.ensure_future(c) for c in coros]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for t in tasks:
            t.cancel()
        results = await asyncio.gather(*tasks, return_exceptions=True)
    for r in results:
        if isinstance(r, Exception) and not isinstance(r, asyncio.CancelledError):
            # Typical: the client vanished while we were sending. Nothing to report beyond debug.
            logger.debug("Overlay relay connection ended: %s", type(r).__name__)


async def serve_without_redis(websocket, camera_id: str) -> None:
    """No REDIS_URL on this server: say so once and keep the socket open (the client would otherwise
    reconnect in a loop); the live video does not need it."""
    await websocket.send_text(_dumps({"type": "hello", "camera_id": camera_id, "v": SCHEMA_VERSION,
                                      "overlay": False}))
    try:
        await _receiver(websocket)
    except Exception:
        pass


def build_detections_relay(settings) -> Optional[DetectionsRelay]:
    """``None`` without ``REDIS_URL``."""
    if not settings.redis_url:
        return None
    import redis.asyncio as aioredis

    block_s = settings.detections_ws_block_ms / 1000.0
    client = aioredis.Redis.from_url(
        settings.redis_url,
        socket_connect_timeout=2.0,
        # Must outlive the XREAD BLOCK wait, otherwise every idle wait would look like a Redis failure.
        socket_timeout=block_s + 5.0,
        socket_keepalive=True,
        health_check_interval=30,
        max_connections=settings.detections_ws_max_connections,
    )
    return DetectionsRelay(client, block_ms=settings.detections_ws_block_ms)
