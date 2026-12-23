"""Token endpoints. All of them need the user's Supabase JWT and ownership of the camera."""

import logging
from typing import Optional
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Depends, Request
from starlette.concurrency import run_in_threadpool

from app.core.auth import AuthUser, CameraAccessService, camera_owner, current_user, get_camera_access
from app.core.config import settings
from app.core.tokens import issue_viewer_token

logger = logging.getLogger(__name__)

router = APIRouter(tags=["Authentication"])


def _public_base(request: Request, configured: Optional[str], port: int) -> str:
    """``configured`` (MEDIAMTX_*_PUBLIC_URL) or the API request's scheme + host with MediaMTX's port."""
    if configured:
        return configured.rstrip("/")
    host = request.url.hostname or "127.0.0.1"
    if ":" in host:  # IPv6 literal
        host = f"[{host}]"
    return f"{request.url.scheme}://{host}:{port}"


def live_sources(request: Request, camera_id: str, token: str) -> dict:
    """Where the browser can watch ``camera_id`` with ``token`` (P2-4), in the order it should try.

    media_server: WebRTC/WHEP then LL-HLS on MediaMTX (absolute URLs; send the token as
    ``Authorization: Bearer``), MJPEG unavailable (no recorder in the API). legacy_ws: MJPEG only (boxes
    already drawn by the server). ``detections_ws`` (path on this server, ``?token=`` included) is the
    overlay relay; null without REDIS_URL or in legacy_ws mode (no worker detections to draw).
    """
    query = urlencode({"camera_id": camera_id, "token": token})
    path = f"cam/{quote(camera_id, safe='')}"
    if settings.pipeline_mode == "media_server":
        return {
            "whep_url": f"{_public_base(request, settings.mediamtx_webrtc_public_url, 8889)}/{path}/whep",
            "hls_url": f"{_public_base(request, settings.mediamtx_hls_public_url, 8888)}/{path}/index.m3u8",
            "mjpeg_url": None,
            "detections_ws": (f"/ws/detections/{quote(camera_id, safe='')}?" + urlencode({"token": token}))
            if settings.redis_url else None,
        }
    return {"whep_url": None, "hls_url": None, "mjpeg_url": "/video_stream?" + query, "detections_ws": None}


@router.post("/cameras/{camera_id}/stream-token")
def create_stream_token(request: Request, camera_id: str = Depends(camera_owner),
                        user: AuthUser = Depends(current_user)):
    """Short-lived token (``expires_in`` s, default 60) to open a live view of this camera: MJPEG
    ``<img src="/video_stream?camera_id=…&token=…">`` (legacy_ws), WebRTC/WHEP or LL-HLS on MediaMTX and the
    overlay websocket (media_server). Checked when the viewer connects; an open stream keeps running after
    it expires, so the website fetches a fresh one for every (re)connect. ``live`` lists the sources."""
    token, ttl = issue_viewer_token("stream", camera_id, user.id)
    return {
        "token": token,
        "expires_in": ttl,
        "stream_url": "/video_stream?" + urlencode({"camera_id": camera_id, "token": token}),
        "pipeline_mode": settings.pipeline_mode,
        "live": live_sources(request, camera_id, token),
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
