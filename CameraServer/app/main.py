import threading
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware


from app.api import auth_routes, stream_routes, video_routes, ws_routes, zones_routes, image_routes, ai_feature_routes
from app.services.camera_service import CameraManager
from app.services.restricted_zone_service import RestrictedZoneService
from app.services.face_embedding_service import FaceEmbeddingService
from app.services.face_recognition_service import FaceRecognitionService


app = FastAPI(title="Camera Streaming Server")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


face_embedding_service = FaceEmbeddingService()
face_recognition_service = FaceRecognitionService(face_embedding_service)
zone_service = RestrictedZoneService()
camera_manager = CameraManager(zone_service, face_recognition_service)


@app.on_event("startup")
def startup():
    app.state.active_tokens = {}
    app.state.active_tokens_lock = threading.Lock()
    app.state.token_stop_events = {}
    app.state.token_events_lock = threading.Lock()
    app.state.restricted_zone_service = zone_service
    app.state.camera_manager = camera_manager
    app.state.face_embedding_service = face_embedding_service
    app.state.face_recognition_service = face_recognition_service
    app.state.verbose = True


app.include_router(auth_routes.router)
app.include_router(stream_routes.router)
app.include_router(video_routes.router)
app.include_router(ws_routes.router)
app.include_router(zones_routes.router)
app.include_router(image_routes.router)
app.include_router(ai_feature_routes.router)

# uvicorn app.main:app --host 0.0.0.0 --port 8000