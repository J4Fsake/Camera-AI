"""Event consumer process (P2-3): ``python -m app.event_consumer`` (run from ``CameraServer/``).

Reads the ``events`` stream as consumer group ``EVENT_CONSUMER_GROUP`` (``notifier``), stores each event
(``events`` row), notifies the camera owner's accounts and records every delivery in
``notification_log``; at-least-once with idempotent notifications, failing entries are retried and
end up in ``events:dlq`` (see ``consumer.py`` / ``processor.py``). Run as many as needed: entries are
spread over the consumers of the group. ``/metrics`` + ``/healthz`` on ``EVENT_CONSUMER_METRICS_PORT``.
Never imports FastAPI (checked by tests/test_event_consumer.py).

    python -m app.event_consumer                   # consume
    python -m app.event_consumer --replay-dlq [N]  # move (up to N) dead letters back to the stream

SIGTERM / SIGINT: finish the current batch, then exit; a second signal also aborts the notification
in progress (its entry stays pending and is redelivered).
"""

import argparse
import logging
import signal
import socket
import sys
import threading

from app.core.config import env_file_note, settings
from app.core.logging import setup_logging

logger = logging.getLogger("app.event_consumer")


def consumer_name() -> str:
    return settings.event_consumer_name or socket.gethostname() or "consumer"


def build_describer(cfg):
    """P5-1: the AI description step, or ``None`` when ``AI_DESCRIBE_ENABLED`` is off / no API key."""
    if not cfg.ai_describe_enabled:
        return None
    if not cfg.anthropic_api_key:
        logger.warning("AI_DESCRIBE_ENABLED is on but ANTHROPIC_API_KEY is not set: events are not described")
        return None
    from app.ai_search.describer import EventDescriber

    describer = EventDescriber(cfg)
    describer.start()
    logger.info("AI event descriptions on (model %s, opt-in per camera, <= %d/min, budget $%.2f per owner and day)",
                cfg.ai_describe_model, cfg.ai_describe_max_per_minute, cfg.ai_describe_daily_budget_usd)
    return describer


def build_consumer(redis_client, *, abort: threading.Event, notifier=None, accounts=None, events_repo=None,
                   log_repo=None, cfg=None, describer=None):
    from app.event_consumer.consumer import EventConsumer
    from app.event_consumer.processor import EventProcessor

    cfg = cfg or settings
    if notifier is None:
        from app.services.notification_service import NotificationService

        notifier = NotificationService(attempts=cfg.event_consumer_notify_attempts, stop_event=abort)
    if accounts is None:
        from app.services.notification_accounts import account_cache as accounts
    if events_repo is None:
        from app.database.repositories.event_repository import EventRepository as events_repo
    if log_repo is None:
        from app.database.repositories.notification_log_repository import NotificationLogRepository as log_repo
    processor = EventProcessor(notifier=notifier, accounts=accounts, events_repo=events_repo, log_repo=log_repo,
                               snapshot_root=str(cfg.saved_images_path), describer=describer)
    return EventConsumer(
        redis_client, processor,
        consumer=cfg.event_consumer_name or consumer_name(),
        group=cfg.event_consumer_group,
        dlq_maxlen=cfg.events_dlq_maxlen,
        start_id=cfg.event_consumer_group_start_id,
        batch_size=cfg.event_consumer_batch_size,
        block_ms=cfg.event_consumer_block_ms,
        min_idle_ms=cfg.event_consumer_min_idle_ms,
        claim_interval=cfg.event_consumer_claim_interval_seconds,
        max_deliveries=cfg.event_consumer_max_deliveries,
        abort=abort,
    )


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.event_consumer", description="Event consumer (P2-3)")
    ap.add_argument("--replay-dlq", nargs="?", type=int, const=-1, default=None, metavar="N",
                    help="move up to N (default: all) entries of events:dlq back to the events stream and exit")
    args = ap.parse_args(argv)

    setup_logging(settings.log_level, settings.log_format)
    if not settings.redis_url:
        logger.error("REDIS_URL is not set: the event consumer reads the events stream and cannot run without it")
        return 2

    from app.messaging.redis_bus import connect

    # The socket timeout must outlast XREADGROUP BLOCK.
    redis_client = connect(settings.redis_url, socket_timeout=settings.event_consumer_block_ms / 1000 + 5)

    if args.replay_dlq is not None:
        from app.event_consumer.consumer import replay_dlq

        limit = None if args.replay_dlq < 0 else args.replay_dlq
        moved = replay_dlq(redis_client, maxlen=settings.events_stream_maxlen, limit=limit)
        logger.info("Replayed %d dead letter(s) to the events stream", moved)
        return 0

    from app.worker.http import HealthServer

    stop, abort = threading.Event(), threading.Event()

    def _on_signal(signum, _frame):
        if stop.is_set():
            logger.warning("Signal %s again: aborting the delivery in progress", signum)
            abort.set()
        else:
            logger.info("Signal %s: finishing the current batch, then exiting", signum)
            stop.set()

    signal.signal(signal.SIGINT, _on_signal)
    signal.signal(signal.SIGTERM, _on_signal)

    logger.info(env_file_note())
    consumer = build_consumer(redis_client, abort=abort, describer=build_describer(settings))
    stale_after = max(120.0, 3 * settings.event_consumer_block_ms / 1000)

    def health():
        import time

        alive = time.monotonic() - consumer.last_progress < stale_after
        body = {
            "status": "ok" if alive else "stalled",
            "consumer": consumer.consumer,
            "group": consumer.group,
            "redis": consumer.redis_ok,
            "pending": consumer.pending,          # refreshed every few seconds
            "dlq_size": consumer.dlq_size,
            "handled": dict(consumer.counts),     # since start: acked / retry / dlq / invalid / trimmed
        }
        return alive, body

    http = None
    if settings.event_consumer_metrics_port:
        http = HealthServer(settings.event_consumer_metrics_host, settings.event_consumer_metrics_port, health,
                            settings.metrics_token)
        http.start()

    logger.info("Event consumer '%s' starting (group %s, batch %d, min idle %d ms, max deliveries %d)",
                consumer.consumer, consumer.group, consumer.batch_size, consumer.min_idle_ms, consumer.max_deliveries)
    try:
        consumer.run(stop)
    finally:
        consumer.processor.notifier.close()
        if consumer.processor.describer is not None:
            consumer.processor.describer.stop()
        if http is not None:
            http.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
