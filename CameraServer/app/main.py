import asyncio
import logging
from contextlib import asynccontextmanager

import uuid

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware

from app.core.config import env_file_note, settings
from app.core.logging import request_id_var, setup_logging

setup_logging(settings.log_level, settings.log_format)

from app.api import auth_routes, stream_routes, video_routes, ws_routes, zones_routes, image_routes, ai_feature_routes, metrics_routes, camera_routes, notification_routes, mediamtx_routes, recording_routes, detections_routes, search_routes  # noqa: E402
from app.api.stream_routes import ViewerRegistry  # noqa: E402
from app.core.auth import CameraAccessService  # noqa: E402
from app.core.health import readiness  # noqa: E402
from app.services.camera_service import CameraManager  # noqa: E402
from app.services.restricted_zone_service import RestrictedZoneService  # noqa: E402
from app.services.face_embedding_service import FaceEmbeddingService  # noqa: E402
from app.services.face_recognition_service import FaceRecognitionService  # noqa: E402
from app.services.face_worker import get_face_worker  # noqa: E402
from app.services.notification_accounts import account_cache  # noqa: E402
from app.ai.inference_engine import get_inference_engine  # noqa: E402
from app.messaging.redis_bus import build_control_publisher  # noqa: E402
from app.services.detections_relay import build_detections_relay  # noqa: E402
from app.services.media_status import build_media_status  # noqa: E402

logger = logging.getLogger(__name__)


# One FaceEngine (RetinaFace + ArcFace, loaded lazily on first use) shared by uploads and by the
# FaceWorker pool that recognizes faces for every camera.
face_worker = get_face_worker()
# One person detector (YOLO, loaded when the first recorder is created) + scheduler thread shared by
# every camera; batches frames of different cameras when the model allows it (P1-5).
inference_engine = get_inference_engine()
face_embedding_service = FaceEmbeddingService()
face_recognition_service = FaceRecognitionService(face_embedding_service)
zone_service = RestrictedZoneService()
camera_manager = CameraManager(zone_service, face_recognition_service, face_worker,
                               inference_engine=inference_engine)
# Control messages to the AI worker (P2-2): zones / embeddings / feature flags changed. No-op without REDIS_URL.
control_bus = build_control_publisher(settings)


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info(env_file_note())
    app.state.viewer_registry = ViewerRegistry()
    app.state.camera_access = CameraAccessService()
    app.state.restricted_zone_service = zone_service
    app.state.camera_manager = camera_manager
    app.state.face_embedding_service = face_embedding_service
    app.state.face_recognition_service = face_recognition_service
    app.state.notification_accounts = account_cache
    app.state.control_bus = control_bus
    # Overlay relay /ws/detections/{id} (P2-4): None without REDIS_URL (the live video works without it).
    app.state.detections_relay = build_detections_relay(settings)
    # media_server: camera status + cameras.is_online from MediaMTX (P2-4, BUG-22); legacy: CameraManager.
    app.state.media_status = build_media_status(settings) if settings.pipeline_mode == "media_server" else None
    if app.state.media_status is not None:
        app.state.media_status.start()
    inference_engine.start()  # scheduler thread (re-opens the engine after a previous shutdown)
    camera_manager.start()   # recorder watchdog: idle timeout, eviction, cameras.is_online
    if settings.pipeline_mode == "media_server":
        if not settings.mediamtx_hook_secret:
            logger.warning("PIPELINE_MODE=media_server without MEDIAMTX_HOOK_SECRET: the MediaMTX auth hook "
                           "answers any caller on a private network")
        logger.info("Camera server started (pipeline: media_server, MediaMTX records, AI in the worker process; "
                    "camera websocket ingest off; control messages %s)",
                    "on" if control_bus.enabled else "OFF (REDIS_URL not set)")
    else:
        logger.info("Camera server started (pipeline: legacy_ws, recordings: %s)", settings.recordings_path)
    yield
    if app.state.media_status is not None:
        await asyncio.to_thread(app.state.media_status.stop)
    if app.state.detections_relay is not None:
        await app.state.detections_relay.aclose()
    # Finalize every open mp4 segment (meta.json "end") and stop the recorder threads.
    await asyncio.to_thread(camera_manager.stop_all)
    face_worker.stop()  # after the recorders stopped: nothing submits any more
    await asyncio.to_thread(inference_engine.stop)  # cancels pending requests, joins the scheduler
    logger.info("Camera server stopped")


_docs = settings.enable_docs
app = FastAPI(
    title="Camera Streaming Server",
    lifespan=lifespan,
    docs_url="/docs" if _docs else None,
    redoc_url="/redoc" if _docs else None,
    openapi_url="/openapi.json" if _docs else None,
)

# Browsers authenticate with a bearer header (no cookies), so credentials stay off.
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-Request-ID"],
    expose_headers=["X-Request-ID"],
)


@app.middleware("http")
async def request_id_middleware(request: Request, call_next):
    """Tag every log line of this request with an id and echo it back as ``X-Request-ID``."""
    supplied = request.headers.get("x-request-id", "")
    # Accept a caller's id only if it is short and printable (it ends up in logs and headers).
    rid = supplied if 0 < len(supplied) <= 64 and supplied.isprintable() and " " not in supplied else uuid.uuid4().hex
    token = request_id_var.set(rid)
    try:
        response = await call_next(request)
    finally:
        request_id_var.reset(token)
    response.headers["X-Request-ID"] = rid
    return response


@app.get("/healthz", tags=["Health"])
def healthz():
    """Liveness probe. The only public route besides the docs."""
    return {"status": "ok"}


@app.get("/readyz", tags=["Health"])
async def readyz(request: Request):
    """Readiness probe: Supabase reachable and the detector weights present (the shared detector loads with the first recorder)."""
    from starlette.concurrency import run_in_threadpool

    ok, checks = await run_in_threadpool(readiness, getattr(request.app.state, "camera_manager", None),
                                         getattr(request.app.state, "control_bus", None))
    return JSONResponse({"status": "ready" if ok else "not_ready", "checks": checks}, status_code=200 if ok else 503)


app.include_router(auth_routes.router)
app.include_router(stream_routes.router)
app.include_router(video_routes.router)
app.include_router(ws_routes.router)
app.include_router(zones_routes.router)
app.include_router(image_routes.router)
app.include_router(ai_feature_routes.router)
app.include_router(camera_routes.router)
app.include_router(notification_routes.router)
app.include_router(metrics_routes.router)
app.include_router(mediamtx_routes.router)
app.include_router(recording_routes.router)
app.include_router(detections_routes.router)
app.include_router(search_routes.router)

# uvicorn app.main:app --host 0.0.0.0 --port 8000   (or add --app-dir CameraServer from the repo root)
