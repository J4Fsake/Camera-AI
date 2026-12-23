"""Typed server settings, read from environment variables and ONE ``.env`` file.

The file is the repo-root ``.env`` (shared by the server, worker, event consumer, docker compose, the
website's Vite build and the camera clients). ``CameraServer/.env`` is read only when there is no
repo-root ``.env`` (old layout). ``CAMERA_AI_ENV_FILE`` overrides the choice (empty = no file at all,
used by the tests). Real environment variables always win over the file.

Relative paths are resolved against ``BASE_DIR`` (the ``CameraServer/`` folder), never against the
current working directory, so the server can be started from anywhere
(``uvicorn app.main:app --app-dir CameraServer``).

Legacy key names from the first ``.env`` layout (``VITE_SUPABASE_*``, ``gmail``, ``app_password``)
are still accepted so existing ``.env`` files keep working.
"""

import os
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal, Optional

from pydantic import AliasChoices, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

# CameraServer/ (this file is CameraServer/app/core/config.py)
BASE_DIR = Path(__file__).resolve().parents[2]
# Repository root (the folder that holds CameraServer/, Website/, Clients/).
REPO_DIR = BASE_DIR.parent
ROOT_ENV_FILE = REPO_DIR / ".env"
LEGACY_ENV_FILE = BASE_DIR / ".env"


def resolve_env_file() -> Path | None:
    """The single .env file the settings read, or None (CAMERA_AI_ENV_FILE="" or no file at all)."""
    override = os.environ.get("CAMERA_AI_ENV_FILE")
    if override is not None:
        return Path(override) if override.strip() else None
    if ROOT_ENV_FILE.is_file():
        return ROOT_ENV_FILE
    if LEGACY_ENV_FILE.is_file():
        return LEGACY_ENV_FILE
    return None


ENV_FILE = resolve_env_file()


def env_file_note() -> str:
    """One log line saying which .env file is in use (and if an old one is being ignored)."""
    if ENV_FILE is None:
        return "Config: no .env file, environment variables only"
    note = f"Config: {ENV_FILE}"
    if ENV_FILE == ROOT_ENV_FILE and LEGACY_ENV_FILE.is_file():
        note += f" ({LEGACY_ENV_FILE} also exists and is IGNORED: move what you still need into {ROOT_ENV_FILE})"
    elif ENV_FILE == LEGACY_ENV_FILE:
        note += f" (old location; move it to {ROOT_ENV_FILE}, the one file for every part of the repo)"
    return note


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    # ---- Supabase (control plane) ----
    supabase_url: str = Field(
        validation_alias=AliasChoices("SUPABASE_URL", "VITE_SUPABASE_URL"),
    )
    # Publishable (anon) key. Only used as a fallback when SUPABASE_SERVICE_ROLE_KEY is not set.
    supabase_key: str = Field(
        validation_alias=AliasChoices("SUPABASE_KEY", "VITE_SUPABASE_PUBLISHABLE_KEY"),
    )
    # Service-role (secret) key: the backend reads cameras/zones/accounts of every user, so it must
    # bypass RLS. Server-side only, never expose it to the website (no VITE_ prefix).
    supabase_service_role_key: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("SUPABASE_SERVICE_ROLE_KEY"),
    )

    # ---- Auth (user JWT, stream tokens) ----
    # Legacy HS256 JWT secret (Dashboard -> Project Settings -> JWT). Needed only if the project still
    # signs access tokens with the shared secret; asymmetric (RS256/ES256) tokens are verified with
    # the project's JWKS and need no secret.
    supabase_jwt_secret: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("SUPABASE_JWT_SECRET"),
    )
    # Defaults derived from SUPABASE_URL: <url>/auth/v1 and <url>/auth/v1/.well-known/jwks.json
    supabase_jwt_issuer: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("SUPABASE_JWT_ISSUER"),
    )
    supabase_jwks_url: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("SUPABASE_JWKS_URL"),
    )
    supabase_jwt_audience: str = Field(
        default="authenticated",
        validation_alias=AliasChoices("SUPABASE_JWT_AUDIENCE"),
    )
    # HMAC key for the short-lived stream/playback tokens (>= 32 chars). Empty = random per process,
    # which is fine for one uvicorn worker but invalidates tokens on restart.
    stream_token_secret: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("STREAM_TOKEN_SECRET"),
    )
    # Live view: the token only has to survive until the <img> connects.
    stream_token_ttl_seconds: int = Field(
        default=60, ge=5, le=3600,
        validation_alias=AliasChoices("STREAM_TOKEN_TTL_SECONDS"),
    )
    # Recorded video: the <video> element re-requests ranges while seeking, so this lives longer.
    playback_token_ttl_seconds: int = Field(
        default=900, ge=30, le=86400,
        validation_alias=AliasChoices("PLAYBACK_TOKEN_TTL_SECONDS"),
    )
    # How long camera owner / admin role lookups are cached.
    auth_cache_ttl_seconds: float = Field(
        default=30.0, ge=0, le=3600,
        validation_alias=AliasChoices("AUTH_CACHE_TTL_SECONDS"),
    )

    # ---- Storage (data plane) ----
    recordings_path: Path = Field(
        default=Path("storage/recordings"),
        validation_alias=AliasChoices("RECORDINGS_PATH"),
    )
    saved_images_path: Path = Field(
        default=Path("storage/saved_images"),
        validation_alias=AliasChoices("SAVED_IMAGES_PATH"),
    )
    known_faces_path: Path = Field(
        default=Path("storage/known_faces"),
        validation_alias=AliasChoices("KNOWN_FACES_PATH"),
    )
    known_face_embeddings_path: Path = Field(
        default=Path("storage/known_face_embeddings"),
        validation_alias=AliasChoices("KNOWN_FACE_EMBEDDINGS_PATH"),
    )

    # ---- Models ----
    yolo_model_path: Path = Field(
        default=Path("app/models/Yolo/best_dynamic.onnx"),
        validation_alias=AliasChoices("YOLO_MODEL_PATH"),
    )

    # Detector backend of the shared InferenceEngine (P3-1, see docs/adr/0003-detector-runtime.md):
    # ultralytics-onnx | onnxruntime | openvino | tflite. YOLO_MODEL_PATH must match the runtime
    # (ONNX file, OpenVINO IR .xml or .tflite).
    detector_backend: Literal["ultralytics-onnx", "onnxruntime", "openvino", "tflite"] = Field(
        default="openvino",
        validation_alias=AliasChoices("DETECTOR_BACKEND"),
    )
    # Intra-op threads of the detector runtime (0 = the runtime's default: all cores). Only the
    # onnxruntime / openvino / tflite backends read it.
    detector_threads: int = Field(default=0, ge=0, le=256, validation_alias=AliasChoices("DETECTOR_THREADS"))
    # Max frames (from different cameras) per detector call. Capped by the model's batch dimension:
    # best.onnx has a fixed batch of 1, so it runs requests one by one (round-robin) on one session.
    inference_batch_size: int = Field(default=4, ge=1, le=64, validation_alias=AliasChoices("INFERENCE_BATCH_SIZE"))
    # How long the first request of a batch may wait for more cameras' frames (only when batch > 1).
    inference_max_wait_ms: float = Field(
        default=10.0, ge=0.0, le=1000.0, validation_alias=AliasChoices("INFERENCE_MAX_WAIT_MS"),
    )
    # A camera worker gives up on one detection after this long (the frame is then treated as a
    # non-detection frame).
    inference_timeout_seconds: float = Field(
        default=5.0, gt=0.0, le=120.0, validation_alias=AliasChoices("INFERENCE_TIMEOUT_SECONDS"),
    )

    # ---- Pipeline ----
    # Run YOLO + tracker on every N-th frame; skipped frames reuse the last tracks for drawing.
    # 1 = every frame; 2 while the shared detector runs one frame at a time (fixed-batch best.onnx).
    frame_skip: int = Field(
        default=2,
        ge=1,
        validation_alias=AliasChoices("FRAME_SKIP"),
    )

    # ---- Recorder lifecycle ----
    # No frame for this long (or the camera websocket closed): finalize the open mp4 segment and mark
    # the recorder IDLE (camera offline). The next frame opens a new segment.
    recorder_idle_timeout_seconds: float = Field(
        default=10.0, gt=0, le=3600,
        validation_alias=AliasChoices("RECORDER_IDLE_TIMEOUT_SECONDS"),
    )
    # An IDLE recorder with no camera connected is stopped (threads joined, models freed) after this.
    recorder_evict_after_seconds: float = Field(
        default=600.0, ge=0, le=7 * 86400,
        validation_alias=AliasChoices("RECORDER_EVICT_AFTER_SECONDS"),
    )

    # ---- Face recognition (async FaceWorker; thresholds get tuned in P3-2) ----
    # Cosine similarity a gallery match needs to count as a vote for that person. 0.37 = FAR <= 0.1 % per frame on
    # LFW with 30 people enrolled (0.28 would be 1 %); the old 0.5 rejected 3 % (clean) to 42 % (CCTV-like) of genuine faces.
    face_threshold: float = Field(default=0.37, ge=-1.0, le=1.0, validation_alias=AliasChoices("FACE_THRESHOLD"))
    # Person boxes smaller than this (width or height, px) are neither recognized nor drawn.
    face_min_box_px: int = Field(default=40, ge=1, validation_alias=AliasChoices("FACE_MIN_BOX_PX"))
    # Quality filter (P3-2: 32 px raises TAR at FAR 0.1 % from 82 % to 97 % on degraded probes): detected faces smaller than this (px) or with a lower detector score are ignored.
    face_min_face_px: int = Field(default=32, ge=0, validation_alias=AliasChoices("FACE_MIN_FACE_PX"))
    face_min_det_score: float = Field(default=0.5, ge=0.0, le=1.0, validation_alias=AliasChoices("FACE_MIN_DET_SCORE"))
    # How a person's several gallery photos are combined into one score: max | mean | top2 (P3-2).
    face_gallery_strategy: Literal["max", "mean", "top2"] = Field(
        default="mean", validation_alias=AliasChoices("FACE_GALLERY_STRATEGY")
    )
    # Blur / pose gates (P3-2, see docs/BENCHMARKS.md): variance of the Laplacian of the face box (0 = off) and
    # nose offset / eye distance (large = off). A rejected crop is a missing vote, not an "Unknown" one.
    face_min_sharpness: float = Field(default=0.0, ge=0.0, validation_alias=AliasChoices("FACE_MIN_SHARPNESS"))
    face_max_yaw: float = Field(default=99.0, ge=0.0, validation_alias=AliasChoices("FACE_MAX_YAW"))
    # Attempts per track before it stays "Unknown"; seconds between retries once the first votes are in.
    face_max_attempts: int = Field(default=10, ge=1, validation_alias=AliasChoices("FACE_MAX_ATTEMPTS"))
    face_retry_interval: float = Field(default=2.0, ge=0.0, validation_alias=AliasChoices("FACE_RETRY_INTERVAL"))
    # Worker threads and queue size of the process-wide FaceWorker (full queue = crop dropped).
    face_workers: int = Field(default=1, ge=1, le=16, validation_alias=AliasChoices("FACE_WORKERS"))
    face_queue_size: int = Field(default=8, ge=1, le=1024, validation_alias=AliasChoices("FACE_QUEUE_SIZE"))
    # ONNX Runtime intra-op threads per face model (0 = ORT default: one spinning thread per core,
    # which competes with YOLO running at the same time).
    face_ort_threads: int = Field(default=2, ge=0, le=64, validation_alias=AliasChoices("FACE_ORT_THREADS"))

    # ---- Intrusion events ----
    # Point of the person box tested against the zone polygons: "foot" (bottom centre, for zones drawn
    # on the floor) or "center" (box centre, the pre-P1-7 behaviour).
    intrusion_anchor: Literal["foot", "center"] = Field(
        default="foot",
        validation_alias=AliasChoices("INTRUSION_ANCHOR"),
    )
    # A person must stay this long inside a zone before an event is raised.
    intrusion_hold_seconds: float = Field(
        default=2.0, ge=0, le=600,
        validation_alias=AliasChoices("INTRUSION_HOLD_SECONDS"),
    )
    # Same (camera, zone, identity or "unknown") raises at most one event per cooldown, whatever the
    # track ids (a person re-acquired under a new id is not reported again).
    event_cooldown_seconds: float = Field(
        default=30.0, ge=0, le=86400,
        validation_alias=AliasChoices("EVENT_COOLDOWN_SECONDS"),
    )

    # ---- Notification delivery ----
    # Attempts per channel and recipient (1 = no retry); waits grow exponentially from
    # NOTIFY_RETRY_INITIAL_SECONDS up to NOTIFY_RETRY_MAX_WAIT_SECONDS between attempts.
    notify_retry_attempts: int = Field(
        default=6, ge=1, le=20,
        validation_alias=AliasChoices("NOTIFY_RETRY_ATTEMPTS"),
    )
    notify_retry_initial_seconds: float = Field(
        default=2.0, ge=0, le=600,
        validation_alias=AliasChoices("NOTIFY_RETRY_INITIAL_SECONDS"),
    )
    notify_retry_max_wait_seconds: float = Field(
        default=60.0, ge=0, le=3600,
        validation_alias=AliasChoices("NOTIFY_RETRY_MAX_WAIT_SECONDS"),
    )
    # Timeout of each Telegram HTTP request and SMTP connection.
    notify_timeout_seconds: float = Field(
        default=15.0, gt=0, le=300,
        validation_alias=AliasChoices("NOTIFY_TIMEOUT_SECONDS"),
    )
    # notification_accounts of a user are re-read from Supabase after this long; the website calls
    # POST /notification-accounts/refresh after an edit to apply it at once.
    notification_accounts_cache_ttl_seconds: float = Field(
        default=60.0, ge=0, le=86400,
        validation_alias=AliasChoices("NOTIFICATION_ACCOUNTS_CACHE_TTL_SECONDS"),
    )

    # ---- Recording (PyAV SegmentWriter, P1-6) ----
    # Off = no mp4 segments at all (Phase 2 moves recording to MediaMTX).
    recording_enabled: bool = Field(default=True, validation_alias=AliasChoices("RECORDING_ENABLED"))
    # Wall-clock segment length, aligned to local time (60 → one file per minute, starting on the minute).
    # A new segment also starts at local midnight, after a camera reconnect and on a resolution change.
    recording_segment_seconds: int = Field(
        default=60, ge=5, le=3600,
        validation_alias=AliasChoices("RECORDING_SEGMENT_SECONDS"),
    )
    # Raw frames waiting for the encoder thread; when full, new frames are dropped (and counted in
    # camera_frames_dropped_total{stage="record_queue"}) instead of slowing the pipeline down.
    recording_queue_frames: int = Field(
        default=60, ge=1, le=1000,
        validation_alias=AliasChoices("RECORDING_QUEUE_FRAMES"),
    )
    # libx264 constant-quality factor (lower = better quality, bigger files; 23 is x264's default).
    recording_crf: int = Field(default=23, ge=0, le=51, validation_alias=AliasChoices("RECORDING_CRF"))

    # ---- Media server (MediaMTX, P2-1) ----
    # legacy_ws: cameras push JPEG over /ws_camera and the API records with its own SegmentWriter.
    # media_server: cameras push H.264 over RTSP/WHIP to MediaMTX, which records; the API's
    # SegmentWriter is off (P2-2 moves the AI onto the RTSP stream).
    pipeline_mode: Literal["legacy_ws", "media_server"] = Field(
        default="legacy_ws",
        validation_alias=AliasChoices("PIPELINE_MODE"),
    )
    # Shared secret MediaMTX sends as the Basic-auth password when it calls
    # POST /internal/mediamtx/auth (authHTTPAddress http://mediamtx:<secret>@api:8000/...).
    # Empty = the hook only answers callers on loopback / private networks.
    mediamtx_hook_secret: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("MEDIAMTX_HOOK_SECRET"),
    )
    # Internal credential for server-side readers (AI worker in P2-2, playback proxy in P2-5): may
    # read / play back every cam/<id> path and use the MediaMTX API, never publish.
    # Empty password = no internal credential.
    mediamtx_internal_user: str = Field(
        default="internal",
        validation_alias=AliasChoices("MEDIAMTX_INTERNAL_USER"),
    )
    mediamtx_internal_password: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("MEDIAMTX_INTERNAL_PASSWORD"),
    )
    # MediaMTX playback server (P2-5: /list and /get over the recorded segments). The API calls it
    # server-side for GET /cameras/{id}/recordings; the browser gets URLs under the *public* base.
    mediamtx_playback_url: str = Field(
        default="http://localhost:9996",
        validation_alias=AliasChoices("MEDIAMTX_PLAYBACK_URL"),
    )
    # Base URL the browser uses for the playback server. Empty = same host name the request came to,
    # port from MEDIAMTX_PLAYBACK_URL (right for the compose stack on one machine); set it when a
    # reverse proxy (P2-3) publishes the playback server under another name / TLS.
    mediamtx_playback_public_url: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("MEDIAMTX_PLAYBACK_PUBLIC_URL"),
    )
    # One playback URL covers at most this much video (MediaMTX stitches segments inside it, so segment
    # boundaries are seamless; /get is not seekable, so a seek asks for a new URL).
    playback_chunk_max_seconds: int = Field(
        default=600, ge=10, le=3600,
        validation_alias=AliasChoices("PLAYBACK_CHUNK_MAX_SECONDS"),
    )
    # Timeout of the API's own calls to the MediaMTX playback server.
    mediamtx_playback_timeout_seconds: float = Field(
        default=5.0, gt=0, le=60,
        validation_alias=AliasChoices("MEDIAMTX_PLAYBACK_TIMEOUT_SECONDS"),
    )
    # Let Prometheus scrape MediaMTX's /metrics without credentials (keep the metrics port off the host).
    mediamtx_metrics_anonymous: bool = Field(
        default=True,
        validation_alias=AliasChoices("MEDIAMTX_METRICS_ANONYMOUS"),
    )

    # ---- AI worker + Redis (P2-2) ----
    # redis://host:6379/0. API: publishes control messages (zones/embeddings/features) when set.
    # Worker: required (detections / events streams, control channel).
    redis_url: Optional[str] = Field(default=None, validation_alias=AliasChoices("REDIS_URL"))
    # Approximate length cap of each detections:<camera_id> stream (XADD MAXLEN ~).
    detections_stream_maxlen: int = Field(
        default=500, ge=10, le=1_000_000, validation_alias=AliasChoices("DETECTIONS_STREAM_MAXLEN"),
    )
    # Approximate length cap of the events stream (read by the event consumer's group, P2-3). Entries
    # trimmed before the consumer got to them are lost (counted as event_consumer_messages_total{outcome="trimmed"}).
    events_stream_maxlen: int = Field(
        default=10_000, ge=100, le=10_000_000, validation_alias=AliasChoices("EVENTS_STREAM_MAXLEN"),
    )
    # MediaMTX control API (discovery, /v3/paths/list) and RTSP base URL, as seen from the worker.
    mediamtx_api_url: str = Field(default="http://127.0.0.1:9997", validation_alias=AliasChoices("MEDIAMTX_API_URL"))
    mediamtx_rtsp_url: str = Field(default="rtsp://127.0.0.1:8554", validation_alias=AliasChoices("MEDIAMTX_RTSP_URL"))
    # How often the worker asks MediaMTX which cameras are online.
    worker_discovery_interval_seconds: float = Field(
        default=2.0, gt=0, le=300, validation_alias=AliasChoices("WORKER_DISCOVERY_INTERVAL_SECONDS"),
    )
    # Detection on every N-th frame the worker takes. The RTSP reader keeps only the newest frame, so
    # 1 (default) adapts to the detector's speed instead of reusing stale boxes.
    worker_frame_skip: int = Field(default=1, ge=1, le=30, validation_alias=AliasChoices("WORKER_FRAME_SKIP"))
    # /metrics + /healthz of the worker.
    worker_metrics_host: str = Field(default="0.0.0.0", validation_alias=AliasChoices("WORKER_METRICS_HOST"))
    worker_metrics_port: int = Field(default=9100, ge=0, le=65535, validation_alias=AliasChoices("WORKER_METRICS_PORT"))
    # RTSP reader: open / read timeouts and the reconnect backoff cap (seconds).
    rtsp_open_timeout_seconds: float = Field(default=10.0, gt=0, le=120, validation_alias=AliasChoices("RTSP_OPEN_TIMEOUT_SECONDS"))
    rtsp_read_timeout_seconds: float = Field(default=5.0, gt=0, le=120, validation_alias=AliasChoices("RTSP_READ_TIMEOUT_SECONDS"))
    rtsp_reconnect_max_seconds: float = Field(
        default=10.0, gt=0, le=300, validation_alias=AliasChoices("RTSP_RECONNECT_MAX_SECONDS"),
    )

    # ---- Event consumer (P2-3, python -m app.event_consumer) ----
    # Consumer group on the events stream. The worker creates it at "$" before its first XADD; the
    # consumer creates it at EVENT_CONSUMER_GROUP_START_ID if missing ("$" = only new events, "0" =
    # everything still in the stream; "$" avoids re-alerting old events on the first deploy).
    event_consumer_group: str = Field(
        default="notifier", min_length=1, max_length=64, validation_alias=AliasChoices("EVENT_CONSUMER_GROUP"),
    )
    event_consumer_group_start_id: str = Field(
        default="$", pattern=r"^(\$|\d+(-\d+)?)$", validation_alias=AliasChoices("EVENT_CONSUMER_GROUP_START_ID"),
    )
    # Consumer name inside the group; empty = host name (stable per container, so a restarted container
    # first re-processes its own pending entries).
    event_consumer_name: Optional[str] = Field(default=None, validation_alias=AliasChoices("EVENT_CONSUMER_NAME"))
    # XREADGROUP COUNT / BLOCK.
    event_consumer_batch_size: int = Field(
        default=10, ge=1, le=1000, validation_alias=AliasChoices("EVENT_CONSUMER_BATCH_SIZE"),
    )
    event_consumer_block_ms: int = Field(
        default=2000, ge=10, le=60_000, validation_alias=AliasChoices("EVENT_CONSUMER_BLOCK_MS"),
    )
    # An entry delivered but not ACKed for this long is re-claimed (XAUTOCLAIM) and processed again: the
    # retry delay of a failed delivery, and how long a crashed consumer's entries wait. The consumer
    # refreshes the idle time of the entry it is working on after every recipient, so a slow delivery
    # is not stolen by another consumer.
    event_consumer_min_idle_ms: int = Field(
        default=30_000, ge=100, le=86_400_000, validation_alias=AliasChoices("EVENT_CONSUMER_MIN_IDLE_MS"),
    )
    # How often to run XAUTOCLAIM.
    event_consumer_claim_interval_seconds: float = Field(
        default=5.0, gt=0, le=3600, validation_alias=AliasChoices("EVENT_CONSUMER_CLAIM_INTERVAL_SECONDS"),
    )
    # Deliveries (XPENDING delivery count) after which a still failing entry goes to events:dlq and is ACKed.
    event_consumer_max_deliveries: int = Field(
        default=5, ge=1, le=100, validation_alias=AliasChoices("EVENT_CONSUMER_MAX_DELIVERIES"),
    )
    # Send attempts per recipient inside one delivery (backoff NOTIFY_RETRY_INITIAL_SECONDS…); the
    # redelivery above is the outer retry, so this stays small (NOTIFY_RETRY_ATTEMPTS is for legacy_ws).
    event_consumer_notify_attempts: int = Field(
        default=3, ge=1, le=20, validation_alias=AliasChoices("EVENT_CONSUMER_NOTIFY_ATTEMPTS"),
    )
    # Approximate length cap of events:dlq.
    events_dlq_maxlen: int = Field(
        default=10_000, ge=100, le=10_000_000, validation_alias=AliasChoices("EVENTS_DLQ_MAXLEN"),
    )
    # /metrics + /healthz of the consumer (0 = off).
    event_consumer_metrics_host: str = Field(
        default="0.0.0.0", validation_alias=AliasChoices("EVENT_CONSUMER_METRICS_HOST"),
    )
    event_consumer_metrics_port: int = Field(
        default=9101, ge=0, le=65535, validation_alias=AliasChoices("EVENT_CONSUMER_METRICS_PORT"),
    )

    # ---- Live view (P2-4) ----
    # Base URLs browsers use to reach MediaMTX's WebRTC (WHEP) and LL-HLS servers, e.g.
    # "https://cam.example.com:8889" behind a proxy. Empty = same host as the API request, ports 8889 / 8888.
    mediamtx_webrtc_public_url: Optional[str] = Field(
        default=None, validation_alias=AliasChoices("MEDIAMTX_WEBRTC_PUBLIC_URL"),
    )
    mediamtx_hls_public_url: Optional[str] = Field(
        default=None, validation_alias=AliasChoices("MEDIAMTX_HLS_PUBLIC_URL"),
    )
    # media_server mode: how often the API asks MediaMTX which cameras publish (GET /cameras/{id}/status,
    # cameras.is_online).
    media_status_poll_seconds: float = Field(
        default=2.0, gt=0, le=300, validation_alias=AliasChoices("MEDIA_STATUS_POLL_SECONDS"),
    )
    # Overlay relay /ws/detections/{id}: XREAD BLOCK timeout (a ping is sent after each empty wait) and
    # the cap on Redis connections it holds (one per open websocket while it waits).
    detections_ws_block_ms: int = Field(
        default=5000, ge=100, le=60000, validation_alias=AliasChoices("DETECTIONS_WS_BLOCK_MS"),
    )
    detections_ws_max_connections: int = Field(
        default=256, ge=1, le=10000, validation_alias=AliasChoices("DETECTIONS_WS_MAX_CONNECTIONS"),
    )

    # ---- Claude: event descriptions + natural-language search (P5-1, docs/adr/0006-nl-event-search.md) ----
    # Without a key, POST /events/search answers 503 and the consumer never describes anything.
    anthropic_api_key: Optional[str] = Field(default=None, validation_alias=AliasChoices("ANTHROPIC_API_KEY"))
    # Master switch of the description step in the event consumer. Even when on, only cameras with
    # cameras.ai_descriptions_enabled = true are described (opt-in per camera, default off).
    ai_describe_enabled: bool = Field(default=False, validation_alias=AliasChoices("AI_DESCRIBE_ENABLED"))
    # Small and cheap: one crop of a person -> four short strings.
    ai_describe_model: str = Field(default="claude-haiku-5-5", validation_alias=AliasChoices("AI_DESCRIBE_MODEL"))
    # Capable: query -> filter (reads the user's camera/zone list, does date arithmetic in the user's timezone).
    ai_search_model: str = Field(default="claude-sonnet-5-5", validation_alias=AliasChoices("AI_SEARCH_MODEL"))
    ai_request_timeout_seconds: float = Field(
        default=30.0, gt=0, le=600, validation_alias=AliasChoices("AI_REQUEST_TIMEOUT_SECONDS"),
    )
    # SDK retries (429 / 5xx / connection) inside one call.
    ai_max_retries: int = Field(default=2, ge=0, le=5, validation_alias=AliasChoices("AI_MAX_RETRIES"))
    # Descriptions: process-wide rate limit and queue; budget is per camera owner and UTC day.
    ai_describe_max_per_minute: int = Field(
        default=10, ge=1, le=600, validation_alias=AliasChoices("AI_DESCRIBE_MAX_PER_MINUTE"),
    )
    ai_describe_daily_budget_usd: float = Field(
        default=0.50, ge=0, validation_alias=AliasChoices("AI_DESCRIBE_DAILY_BUDGET_USD"),
    )
    ai_describe_queue_size: int = Field(default=100, ge=1, validation_alias=AliasChoices("AI_DESCRIBE_QUEUE_SIZE"))
    # The crop sent to Claude is shrunk so its longest side is at most this many pixels.
    ai_describe_image_max_side: int = Field(
        default=512, ge=128, le=2048, validation_alias=AliasChoices("AI_DESCRIBE_IMAGE_MAX_SIDE"),
    )
    # Search: per user.
    ai_search_max_per_minute: int = Field(
        default=6, ge=1, le=600, validation_alias=AliasChoices("AI_SEARCH_MAX_PER_MINUTE"),
    )
    ai_search_daily_budget_usd: float = Field(
        default=0.25, ge=0, validation_alias=AliasChoices("AI_SEARCH_DAILY_BUDGET_USD"),
    )
    ai_search_max_results: int = Field(default=24, ge=1, le=100, validation_alias=AliasChoices("AI_SEARCH_MAX_RESULTS"))
    # Used when the browser does not send its IANA timezone.
    search_default_timezone: str = Field(
        default="Asia/Ho_Chi_Minh", validation_alias=AliasChoices("SEARCH_DEFAULT_TIMEZONE"),
    )
    # USD per million tokens (input, output) of the two models, for the cost counters and the budgets.
    # Defaults are the published prices of the default models; update them together with the model ids.
    ai_describe_price_in_per_mtok: float = Field(
        default=0.10, ge=0, validation_alias=AliasChoices("AI_DESCRIBE_PRICE_IN_PER_MTOK"),
    )
    ai_describe_price_out_per_mtok: float = Field(
        default=0.50, ge=0, validation_alias=AliasChoices("AI_DESCRIBE_PRICE_OUT_PER_MTOK"),
    )
    ai_search_price_in_per_mtok: float = Field(
        default=2.00, ge=0, validation_alias=AliasChoices("AI_SEARCH_PRICE_IN_PER_MTOK"),
    )
    ai_search_price_out_per_mtok: float = Field(
        default=10.00, ge=0, validation_alias=AliasChoices("AI_SEARCH_PRICE_OUT_PER_MTOK"),
    )
    # How long a camera's opt-in flag and a user's cameras/zones are cached (a toggle takes effect within this).
    ai_opt_in_cache_seconds: float = Field(
        default=30.0, ge=0, le=3600, validation_alias=AliasChoices("AI_OPT_IN_CACHE_SECONDS"),
    )
    # Tokenized snapshot URLs (<img src>) of the search results.
    snapshot_token_ttl_seconds: int = Field(
        default=900, ge=30, le=86400, validation_alias=AliasChoices("SNAPSHOT_TOKEN_TTL_SECONDS"),
    )

    # ---- Notification sender accounts ----
    gmail_user: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("GMAIL_USER", "gmail"),
    )
    gmail_app_password: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("GMAIL_APP_PASSWORD", "app_password"),
    )
    telegram_bot_token: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("TELEGRAM_BOT_TOKEN"),
    )

    # ---- Observability ----
    # Bearer token required by GET /metrics. Empty = open (dev). Until P0-4 gives real auth, set it
    # or firewall the port when the server is reachable from outside.
    metrics_token: Optional[str] = Field(
        default=None,
        validation_alias=AliasChoices("METRICS_TOKEN"),
    )

    # ---- MJPEG live view ----
    # JPEG quality of the live stream (encoded once per frame, shared by every viewer).
    mjpeg_quality: int = Field(default=80, ge=1, le=100, validation_alias=AliasChoices("MJPEG_QUALITY"))
    # Max simultaneous /video_stream viewers per camera; 0 = unlimited.
    mjpeg_max_viewers: int = Field(default=10, ge=0, validation_alias=AliasChoices("MJPEG_MAX_VIEWERS"))

    # ---- HTTP / logging ----
    # Comma-separated list, e.g. "http://localhost:8080,https://dash.example.com".
    cors_origins: Annotated[list[str], NoDecode] = Field(
        default=["http://localhost:8080"],
        validation_alias=AliasChoices("CORS_ORIGINS"),
    )
    log_level: Literal["CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG"] = Field(
        default="INFO",
        validation_alias=AliasChoices("LOG_LEVEL"),
    )
    # "json" (one object per line, for Loki/Docker logs) or "text" (human-readable). Docker defaults to json.
    log_format: Literal["json", "text"] = Field(
        default="text",
        validation_alias=AliasChoices("LOG_FORMAT"),
    )
    # Serve /docs, /redoc and /openapi.json (unauthenticated). Turn off in production.
    enable_docs: bool = Field(
        default=True,
        validation_alias=AliasChoices("ENABLE_DOCS"),
    )

    @field_validator(
        "recordings_path",
        "saved_images_path",
        "known_faces_path",
        "known_face_embeddings_path",
        "yolo_model_path",
    )
    @classmethod
    def _resolve_against_base_dir(cls, value: Path) -> Path:
        value = value.expanduser()
        if not value.is_absolute():
            value = BASE_DIR / value
        return value.resolve()

    @field_validator("supabase_url", "supabase_key")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("must not be empty")
        return value

    @field_validator(
        "gmail_user",
        "gmail_app_password",
        "telegram_bot_token",
        "supabase_service_role_key",
        "supabase_jwt_secret",
        "supabase_jwt_issuer",
        "supabase_jwks_url",
        "stream_token_secret",
        "metrics_token",
        "mediamtx_hook_secret",
        "mediamtx_internal_password",
        "redis_url",
        "mediamtx_playback_public_url",
        "event_consumer_name",
        "anthropic_api_key",
    )
    @classmethod
    def _blank_to_none(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        value = value.strip()
        return value or None

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _split_origins(cls, value):
        if isinstance(value, str):
            return [origin.strip() for origin in value.split(",") if origin.strip()]
        return value

    @field_validator("stream_token_secret")
    @classmethod
    def _long_enough(cls, value: Optional[str]) -> Optional[str]:
        if value is not None and len(value) < 32:
            raise ValueError("must be at least 32 characters (e.g. python -c \"import secrets; print(secrets.token_urlsafe(48))\")")
        return value

    @model_validator(mode="after")
    def _distinct_secrets(self):
        # A stream token must never be a valid user JWT (or the other way round).
        if self.stream_token_secret and self.stream_token_secret == self.supabase_jwt_secret:
            raise ValueError("STREAM_TOKEN_SECRET must differ from SUPABASE_JWT_SECRET")
        return self

    @property
    def jwt_issuer(self) -> str:
        return self.supabase_jwt_issuer or f"{self.supabase_url.rstrip('/')}/auth/v1"

    @property
    def jwks_url(self) -> str:
        return self.supabase_jwks_url or f"{self.supabase_url.rstrip('/')}/auth/v1/.well-known/jwks.json"

    @property
    def api_recording_enabled(self) -> bool:
        """The API's own SegmentWriter records only in legacy_ws mode (MediaMTX records otherwise)."""
        return self.recording_enabled and self.pipeline_mode == "legacy_ws"

    @property
    def backend_supabase_key(self) -> str:
        """Key the server uses for Supabase: service role if configured, else the anon key."""
        return self.supabase_service_role_key or self.supabase_key

    @field_validator("log_level", mode="before")
    @classmethod
    def _upper_level(cls, value):
        return value.upper() if isinstance(value, str) else value

    @field_validator("log_format", mode="before")
    @classmethod
    def _lower_format(cls, value):
        return value.strip().lower() if isinstance(value, str) else value


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()

# ------------------------------------------------------------------
# Legacy module-level names (str), kept so existing imports keep working.
# New code should use `settings` instead.
# ------------------------------------------------------------------
SUPABASE_URL = settings.supabase_url
SUPABASE_KEY = settings.supabase_key  # anon key; the server client uses settings.backend_supabase_key

RECORDINGS_PATH = str(settings.recordings_path)
SAVED_IMAGES_PATH = str(settings.saved_images_path)
KNOWN_FACES_PATH = str(settings.known_faces_path)
KNOWN_FACE_EMBEDDINGS_PATH = str(settings.known_face_embeddings_path)

GMAIL = settings.gmail_user
APP_PASSWORD = settings.gmail_app_password
TELEGRAM_BOT_TOKEN = settings.telegram_bot_token
