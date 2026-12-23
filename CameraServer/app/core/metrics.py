"""Prometheus metrics for the camera pipeline.

Only ``camera`` / ``stage`` / ``channel`` / ``status`` labels are used. Never put ``track_id``,
tokens or other unbounded values in a label (cardinality explosion).

The metrics live in the default registry; ``GET /metrics`` is served by ``app/api/metrics_routes.py``.
"""

import time
from contextlib import contextmanager

from prometheus_client import Counter, Gauge, Histogram

# Latency buckets (seconds): 1 ms .. 5 s. Fine at the low end so detect/track p50 is resolvable.
_STAGE_BUCKETS = (
    0.001, 0.002, 0.005, 0.01, 0.02, 0.03, 0.05, 0.075, 0.1, 0.15, 0.2, 0.3, 0.5, 0.75, 1.0, 2.0, 5.0,
)

# ---- Ingest ----
FRAMES_RECEIVED = Counter(
    "camera_frames_received_total",
    "Frames received from the camera (API: JPEG over the websocket; AI worker: frames decoded from RTSP)",
    ["camera"],
)
FRAMES_DROPPED = Counter(
    "camera_frames_dropped_total",
    "Frames discarded before reaching the output "
    "(stage: decode, ingest_queue, worker_drain, idle, record_queue, record_error, "
    "source_replaced = RTSP frame overwritten by a newer one before the AI worker took it)",
    ["camera", "stage"],
)
FRAMES_PROCESSED = Counter(
    "camera_frames_processed_total", "Frames taken off the ingest queue by the worker", ["camera"]
)
PIPELINE_FPS = Gauge(
    "camera_pipeline_fps", "Frames per second the worker thread processes (1 s window)", ["camera"]
)

# ---- Per-stage latency ----
# stage: decode, detect, track, face, draw, record (enqueue), record_encode (encoder thread), encode_mjpeg
STAGE_SECONDS = Histogram(
    "pipeline_stage_seconds", "Time spent per pipeline stage", ["stage"], buckets=_STAGE_BUCKETS
)

# ---- Shared inference engine (ai/inference_engine.py, one detector for every camera) ----
# The "detect" stage of pipeline_stage_seconds is one detector call per batch (scheduler thread).
INFERENCE_BATCH_SIZE = Histogram(
    "inference_batch_size", "Frames per detector call of the shared inference engine",
    buckets=(1, 2, 3, 4, 6, 8, 12, 16, 32),
)
INFERENCE_WAIT_SECONDS = Histogram(
    "inference_wait_seconds", "Time a detection request waited in the engine before its batch started",
    buckets=_STAGE_BUCKETS,
)
INFERENCE_PENDING = Gauge("inference_pending", "Detection requests waiting for the shared inference engine")
INFERENCE_REPLACED = Counter(
    "inference_replaced_total",
    "Detection requests replaced by a newer frame of the same camera before they ran (latest-only)",
    ["camera"],
)

# ---- Face recognition (async FaceWorker, shared by all cameras) ----
# The "face" stage of pipeline_stage_seconds is observed on the worker thread (detect+embed+match).
FACE_QUEUE_DEPTH = Gauge("face_queue_depth", "Face crops waiting for the FaceWorker pool")
FACE_DROPPED = Counter(
    "face_dropped_total", "Face crops dropped because the FaceWorker queue was full", ["camera"]
)

# ---- MJPEG viewers ----
MJPEG_VIEWERS = Gauge("mjpeg_viewers", "Open MJPEG connections", ["camera"])
MJPEG_FRAMES_SENT = Counter("mjpeg_frames_sent_total", "MJPEG frames yielded to viewers", ["camera"])
MJPEG_BYTES_SENT = Counter("mjpeg_bytes_sent_total", "MJPEG bytes yielded to viewers", ["camera"])

# ---- Events / notifications ----
EVENT_QUEUE_DEPTH = Gauge("event_queue_depth", "Pending intrusion events", ["camera"])
# status: created (accepted by the event sink), deduped (same camera/zone/identity within the cooldown),
# db_error (row could not be written; the notification is still sent),
# stream_error (AI worker: event lost, XADD events did not succeed before the pipeline stopped)
EVENTS = Counter("events_total", "Intrusion events by outcome", ["status"])
EVENTS_DROPPED = Counter(
    "events_dropped_total", "Intrusion events lost because the event queue was full (or the recorder stopped)",
    ["camera"],
)
NOTIFICATIONS = Counter(
    "notifications_total",
    "Notification deliveries per recipient (channel: gmail|telegram|sms; status: ok = delivered, "
    "error = failed after all retries, retry = one failed attempt that will be retried, "
    "skipped = channel not configured / not supported)",
    ["channel", "status"],
)

# ---- AI worker process (app.worker, P2-2): Redis Streams + MediaMTX discovery ----
REDIS_PUBLISHED = Counter(
    "redis_published_total", "Entries added to a Redis stream (stream: detections | events)", ["stream"]
)
REDIS_PUBLISH_ERRORS = Counter(
    "redis_publish_errors_total",
    "Redis stream entries that could not be added (stream: detections | events; detections are dropped)",
    ["stream"],
)
REDIS_PUBLISH_DROPPED = Counter(
    "redis_publish_dropped_total", "Detection entries dropped because the publisher buffer was full",
)
CONTROL_MESSAGES = Counter(
    "control_messages_total",
    "Control messages (type: zones_updated | embeddings_updated | features_changed | invalid; "
    "role: sent by the API | applied by the worker)",
    ["type", "role"],
)
WORKER_PIPELINES = Gauge("worker_pipelines", "Camera pipelines running in the AI worker")
WORKER_ONLINE_CAMERAS = Gauge("worker_online_cameras", "Camera paths MediaMTX reports ready (last discovery)")
DISCOVERY_ERRORS = Counter("worker_discovery_errors_total", "Failed MediaMTX /v3/paths/list calls")
RTSP_RECONNECTS = Counter(
    "rtsp_reconnects_total", "RTSP (re)connection attempts of the AI worker after a failure or end of stream",
    ["camera"],
)
# Frame timestamp (PTS mapped to wall time) → detections entry handed to Redis.
DETECTION_LATENCY = Histogram(
    "detection_latency_seconds", "Frame timestamp to detections entry published (AI worker)",
    buckets=_STAGE_BUCKETS,
)

# Overlay relay /ws/detections/{camera_id} (P2-4)
DETECTIONS_WS_CLIENTS = Gauge("detections_ws_clients", "Open overlay websockets", ["camera"])
DETECTIONS_WS_SENT = Counter("detections_ws_messages_total", "Detections entries sent to overlay websockets",
                             ["camera"])
DETECTIONS_WS_SKIPPED = Counter(
    "detections_ws_skipped_total",
    "Detections entries not sent because a newer one was already available (slow viewer, latest-only)",
    ["camera"],
)
MEDIA_STATUS_ERRORS = Counter("media_status_errors_total", "Failed MediaMTX /v3/paths/list polls of the API")


# ---- Event consumer process (app.event_consumer, P2-3): notifier group on the events stream ----
EVENT_CONSUMER_MESSAGES = Counter(
    "event_consumer_messages_total",
    "Entries of the events stream handled by the consumer (outcome: acked = stored + notified, "
    "retry = left pending for redelivery, dlq = moved to events:dlq and ACKed, invalid = undecodable "
    "(also sent to the DLQ), trimmed = pending entry already trimmed from the stream)",
    ["outcome"],
)
EVENT_CONSUMER_SECONDS = Histogram(
    "event_consumer_processing_seconds", "Time to process one events entry (DB + notifications)",
    buckets=(0.01, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0, 120.0),
)
EVENT_DELIVERY_LATENCY = Histogram(
    "event_delivery_latency_seconds", "Event detected (ts) to its entry ACKed by the consumer",
    buckets=(0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0, 300.0, 900.0),
)
# Gauges refreshed by the consumer every few seconds (each consumer reports the same group-wide value:
# aggregate with max(), not sum()).
REDIS_STREAM_PENDING = Gauge(
    "redis_stream_pending", "Entries delivered to the consumer group but not ACKed yet (XPENDING)",
    ["stream", "group"],
)
DLQ_SIZE = Gauge("dlq_size", "Entries in the dead-letter stream (XLEN)", ["stream"])


# ---- Claude calls (P5-1): event descriptions in the event consumer, query -> filter in the API ----
AI_REQUESTS = Counter(
    "ai_requests_total",
    "Claude requests by kind (describe | search) and outcome (ok, error, refused, invalid, "
    "skipped_optout, skipped_budget, skipped_rate, skipped_off, skipped_exists, dropped)",
    ["kind", "outcome"],
)
AI_TOKENS = Counter("ai_tokens_total", "Claude tokens billed", ["kind", "direction"])
AI_COST_USD = Counter("ai_cost_usd_total", "Estimated Claude spend in USD (tokens x configured price)", ["kind"])
AI_SECONDS = Histogram(
    "ai_request_seconds", "Wall time of one Claude request (including SDK retries)", ["kind"],
    buckets=(0.25, 0.5, 1.0, 2.0, 4.0, 8.0, 15.0, 30.0, 60.0),
)
AI_QUEUE_DEPTH = Gauge("ai_describe_queue_depth", "Events waiting for a description")


@contextmanager
def stage_timer(stage: str):
    """``with stage_timer("detect"): ...`` observes the elapsed time in pipeline_stage_seconds."""
    start = time.perf_counter()
    try:
        yield
    finally:
        STAGE_SECONDS.labels(stage).observe(time.perf_counter() - start)
