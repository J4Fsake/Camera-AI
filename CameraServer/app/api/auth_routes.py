from fastapi import APIRouter, Request, HTTPException
from pydantic import BaseModel
import logging
import secrets

from app.utils.helper import Helper
from app.database.repositories.camera_repository import CameraRepository

logger = logging.getLogger(__name__)

router = APIRouter(tags=["Authentication"])


class CameraLoginRequest(BaseModel):
    camera_id: str
    password: str


@router.post("/auth_video")
def authenticate(request: Request, data: CameraLoginRequest):
    camera_id = data.camera_id
    password = data.password

    app = request.app
    active_tokens = app.state.active_tokens

    resp = CameraRepository.get_camera_by_id(camera_id)

    if resp.data is None:
        raise HTTPException(status_code=404, detail="Camera not found")
    
    if not Helper.verify_password(password, resp.data["password"]):
        raise HTTPException(status_code=401, detail="Invalid password")

    token = secrets.token_hex(16)

    active_tokens[token] = 0

    logger.info("Stream token %s... created for camera=%s", token[:8], camera_id)

    return {
        "stream_url": f"/video_stream?token={token}"
    }