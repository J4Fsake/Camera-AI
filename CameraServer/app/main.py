import logging
import threading
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.core.config import settings
from app.core.logging import setup_logging

setup_logging(settings.log_level)

from app.api import auth_routes, stream_routes, video_routes, ws_routes, zones_routes, image_routes, ai_feature_routes, metrics_routes  # noqa: E402
from app.services.camera_service import CameraManager  # noqa: E402
from app.services.restricted_zone_service import RestrictedZoneService  # noqa: E402
from app.services.face_embedding_service import FaceEmbeddingService  # noqa: E402
from app.services.face_recognition_service import FaceRecognitionService  # noqa: E402

logger = logging.getLogger(__name__)


face_embedding_service = FaceEmbeddingService()
face_recognition_service = FaceRecognitionService(face_embedding_service)
zone_service = RestrictedZoneService()
camera_manager = CameraManager(zone_service, face_recognition_service)


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.active_tokens = {}
    app.state.active_tokens_lock = threading.Lock()
    app.state.token_stop_events = {}
    app.state.token_events_lock = threading.Lock()
    app.state.restricted_zone_service = zone_service
    app.state.camera_manager = camera_manager
    app.state.face_embedding_service = face_embedding_service
    app.state.face_recognition_service = face_recognition_service
    logger.info("Camera server started (recordings: %s)", settings.recordings_path)
    yield


app = FastAPI(title="Camera Streaming Server", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_methods=["*"],
    allow_headers=["*"],
)


app.include_router(auth_routes.router)
app.include_router(stream_routes.router)
app.include_router(video_routes.router)
app.include_router(ws_routes.router)
app.include_router(zones_routes.router)
app.include_router(image_routes.router)
app.include_router(ai_feature_routes.router)
app.include_router(metrics_routes.router)

# uvicorn app.main:app --host 0.0.0.0 --port 8000   (or add --app-dir CameraServer from the repo root)
