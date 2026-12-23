from fastapi import APIRouter, Depends, Request

from app.core.auth import camera_owner

router = APIRouter(tags=["Cameras"])


@router.get("/cameras/{camera_id}/status")
def camera_status(request: Request, camera_id: str = Depends(camera_owner)):
    """Live state from the server's point of view (owner or admin).

    ``state``: ``active`` (frames arriving, ``online`` true), ``idle`` (camera disconnected or silent
    for RECORDER_IDLE_TIMEOUT_SECONDS; recorder kept until RECORDER_EVICT_AFTER_SECONDS) or ``offline``
    (no recorder). ``connected``: a camera websocket is attached. Never creates a recorder.
    """
    return request.app.state.camera_manager.status(camera_id)
