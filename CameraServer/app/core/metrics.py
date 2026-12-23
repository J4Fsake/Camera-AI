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
    "camera_frames_received_total", "JPEG frames received from the camera websocket", ["camera"]
)
FRAMES_DROPPED = Counter(
    "camera_frames_dropped_total",
    "Frames discarded before reaching the output "
    "(stage: decode, ingest_queue, worker_drain, idle, record_queue, record_error)",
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
# db_error (row could not be written; the notification is still sent)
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


@contextmanager
def stage_timer(stage: str):
    """``with stage_timer("detect"): ...`` observes the elapsed time in pipeline_stage_seconds."""
    start = time.perf_counter()
    try:
        yield
    finally:
        STAGE_SECONDS.labels(stage).observe(time.perf_counter() - start)
