from fastapi import APIRouter, Depends, Request

from app.core.auth import camera_owner

router = APIRouter(tags=["Cameras"])


@router.get("/cameras/{camera_id}/status")
def camera_status(request: Request, camera_id: str = Depends(camera_owner)):
    """Live state from the server's point of view (owner or admin).

    ``state``: ``active`` (frames arriving, ``online`` true), ``idle`` (camera disconnected or silent
    for RECORDER_IDLE_TIMEOUT_SECONDS; recorder kept until RECORDER_EVICT_AFTER_SECONDS) or ``offline``
    (no recorder). ``connected``: a camera websocket is attached. Never creates a recorder.

    ``PIPELINE_MODE=media_server`` (P2-4): the same keys come from MediaMTX's path state (``active`` =
    the camera publishes, ``connected`` = a publisher is attached, ``viewers`` = WebRTC sessions + HLS
    muxer) plus ``source: "mediamtx"``, ``bitrate_kbps``, ``readers`` and ``ai`` (newest detections entry:
    ``active``, ``fps``, ``last_detection_age_seconds``; null without Redis). ``fps`` is the worker's.
    """
    media_status = getattr(request.app.state, "media_status", None)
    if media_status is not None:
        return media_status.status(camera_id)
    return request.app.state.camera_manager.status(camera_id)
