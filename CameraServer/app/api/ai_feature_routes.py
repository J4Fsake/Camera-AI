from pydantic import BaseModel
from fastapi import APIRouter, Depends, Request

from app.core.auth import camera_owner


router = APIRouter(tags=["Features"])


class FeatureToggleRequest(BaseModel):
    enabled: bool


@router.post("/cameras/{camera_id}/features/face-recognition")
def change_state_of_face_recognition(
    request: Request,
    body: FeatureToggleRequest,
    camera_id: str = Depends(camera_owner),
):
    camera_manager = request.app.state.camera_manager
    recorder = camera_manager.get_or_create(camera_id)

    recorder.set_face_recognition(body.enabled)

    return {
        "camera_id": camera_id,
        "face_recognition_enabled": body.enabled
    }


@router.post("/cameras/{camera_id}/features/person-detection")
def change_state_of_person_detection(
    request: Request,
    body: FeatureToggleRequest,
    camera_id: str = Depends(camera_owner),
):
    camera_manager = request.app.state.camera_manager
    recorder = camera_manager.get_or_create(camera_id)

    recorder.set_person_detection(body.enabled)

    return {
        "camera_id": camera_id,
        "person_detection_enabled": body.enabled
    }
