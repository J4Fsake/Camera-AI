"""Token endpoints. All of them need the user's Supabase JWT and ownership of the camera."""

import logging
from urllib.parse import urlencode

from fastapi import APIRouter, Depends
from starlette.concurrency import run_in_threadpool

from app.core.auth import AuthUser, CameraAccessService, camera_owner, current_user, get_camera_access
from app.core.tokens import issue_viewer_token

logger = logging.getLogger(__name__)

router = APIRouter(tags=["Authentication"])


@router.post("/cameras/{camera_id}/stream-token")
def create_stream_token(camera_id: str = Depends(camera_owner), user: AuthUser = Depends(current_user)):
    """Short-lived token for ``<img src="/video_stream?camera_id=…&token=…">`` (checked when the
    viewer connects; an open stream keeps running after it expires)."""
    token, ttl = issue_viewer_token("stream", camera_id, user.id)
    return {
        "token": token,
        "expires_in": ttl,
        "stream_url": "/video_stream?" + urlencode({"camera_id": camera_id, "token": token}),
    }


@router.post("/cameras/{camera_id}/playback-token")
def create_playback_token(camera_id: str = Depends(camera_owner), user: AuthUser = Depends(current_user)):
    """Token for ``<video src="/play_video?camera_id=…&filename=…&token=…">``. Checked on every
    (range) request, so it lives longer than a stream token."""
    token, ttl = issue_viewer_token("playback", camera_id, user.id)
    return {"token": token, "expires_in": ttl}


@router.post("/cameras/{camera_id}/device-token")
async def rotate_device_token(
    camera_id: str = Depends(camera_owner),
    user: AuthUser = Depends(current_user),
    access: CameraAccessService = Depends(get_camera_access),
):
    """Create or rotate the camera's device token. The plaintext is returned only here; the DB keeps
    its SHA-256. Rotating invalidates the old token for new connections (an open one keeps going)."""
    token = await run_in_threadpool(access.rotate_device_token, camera_id)
    logger.info("Device token rotated for camera=%s by user=%s", camera_id, user.id)
    return {"camera_id": camera_id, "device_token": token}
