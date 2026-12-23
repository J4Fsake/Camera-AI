from pydantic import BaseModel
from fastapi import APIRouter, Depends, Request

from app.api.control import publish_control
from app.core.auth import camera_owner
from app.messaging.schemas import features_changed


router = APIRouter(tags=["Features"])


class FeatureToggleRequest(BaseModel):
    enabled: bool


@router.post("/cameras/{camera_id}/features/face-recognition")
def change_state_of_face_recognition(
    request: Request,
    body: FeatureToggleRequest,
    camera_id: str = Depends(camera_owner),
):
    # Offline camera: nothing to apply (no model is loaded); the website persists the flag to
    # Supabase and a recorder reads it when the camera connects.
    recorder = request.app.state.camera_manager.get(camera_id)
    if recorder is not None:
        recorder.set_face_recognition(body.enabled)
    workers = publish_control(request, features_changed(camera_id, face_recognition=body.enabled))

    return {
        "camera_id": camera_id,
        "face_recognition_enabled": body.enabled,
        "live": recorder is not None or workers > 0,
    }


@router.post("/cameras/{camera_id}/features/person-detection")
def change_state_of_person_detection(
    request: Request,
    body: FeatureToggleRequest,
    camera_id: str = Depends(camera_owner),
):
    recorder = request.app.state.camera_manager.get(camera_id)
    if recorder is not None:
        recorder.set_person_detection(body.enabled)
    workers = publish_control(request, features_changed(camera_id, person_detection=body.enabled))

    return {
        "camera_id": camera_id,
        "person_detection_enabled": body.enabled,
        "live": recorder is not None or workers > 0,
    }
