from fastapi import APIRouter, Depends, Request, HTTPException, Query
from fastapi.responses import StreamingResponse
import asyncio
import logging
import threading
from contextlib import aclosing
from typing import Optional
from pydantic import BaseModel

from app.core.auth import AuthUser, current_user
from app.core.config import settings
from app.core.metrics import MJPEG_BYTES_SENT, MJPEG_FRAMES_SENT
from app.core.tokens import TokenError, WrongCameraError, verify_viewer_token
from app.services.frame_hub import MEDIA_TYPE

logger = logging.getLogger(__name__)

router = APIRouter(tags=["Streaming"])


class ViewerRegistry:
    """Open MJPEG viewers per stream-token id, so ``/close_stream`` can stop them.

    Events are created and set on the event loop only (both routes using them are ``async``).
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._viewers: dict[str, set[asyncio.Event]] = {}

    def add(self, token_id: str) -> asyncio.Event:
        ev = asyncio.Event()
        with self._lock:
            self._viewers.setdefault(token_id, set()).add(ev)
        return ev

    def remove(self, token_id: str, ev: asyncio.Event) -> None:
        with self._lock:
            evs = self._viewers.get(token_id)
            if evs is not None:
                evs.discard(ev)
                if not evs:
                    del self._viewers[token_id]

    def stop(self, token_id: str) -> int:
        with self._lock:
            evs = list(self._viewers.get(token_id, ()))
        for ev in evs:
            ev.set()
        return len(evs)

    def count(self) -> int:
        with self._lock:
            return sum(len(v) for v in self._viewers.values())


@router.get("/video_stream")
async def video_feed(request: Request, camera_id: str, token: Optional[str] = None,
                     max_fps: Optional[float] = Query(None, gt=0, le=60,
                                                      description="optional per-viewer frame rate cap")):
    """MJPEG for ``<img src>``: auth is the short-lived stream token from
    ``POST /cameras/{id}/stream-token`` (signature, expiry and camera are checked here)."""
    app = request.app
    try:
        viewer = verify_viewer_token(token, "stream", camera_id)
    except WrongCameraError:
        raise HTTPException(status_code=403, detail="Token is not valid for this camera")
    except TokenError:
        raise HTTPException(status_code=401, detail="Invalid or expired stream token")

    if settings.pipeline_mode == "media_server":
        # No recorder (and no drawn frames) in the API: the live view is WebRTC/LL-HLS on MediaMTX (P2-4).
        raise HTTPException(status_code=409, detail="MJPEG is not available in media_server mode; "
                                                    "use the WebRTC/HLS sources of POST /cameras/{id}/stream-token")

    registry: ViewerRegistry = app.state.viewer_registry
    camera_manager = app.state.camera_manager
    token_id = viewer.token_id

    # Viewers never create a recorder (no model loading for an offline camera). An IDLE recorder still
    # serves: the viewer waits until the camera sends again; eviction closes the hub and ends the stream.
    recorder = camera_manager.get(viewer.camera_id)
    if recorder is None:
        raise HTTPException(status_code=404, detail="Camera is offline")
    hub = recorder.hub
    if hub.is_full():
        raise HTTPException(status_code=503, detail="Too many viewers for this camera")

    async def generate():
        # Async all the way: waits for the worker to publish a new frame (no polling, no blocking
        # call on the event loop). The hub hands out the newest frame only, so slow viewers skip frames.
        # Registered here (not before) so nothing leaks if the client drops before the body starts.
        stop_event = registry.add(token_id)
        logger.info("Viewer connected: camera=%s user=%s viewers=%d", camera_id, viewer.user_id, registry.count())
        try:
            async with aclosing(hub.frames(max_fps=max_fps)) as frames:
                async for frame in frames:
                    # check stop_event set (manual close)
                    if stop_event.is_set():
                        logger.info("Stream stopped: camera=%s token_id=%s", camera_id, token_id)
                        break
                    if frame is None:
                        # no new frame for a while: check client disconnect
                        if await request.is_disconnected():
                            logger.info("Viewer disconnected: camera=%s token_id=%s", camera_id, token_id)
                            break
                        continue

                    MJPEG_FRAMES_SENT.labels(camera_id).inc()
                    MJPEG_BYTES_SENT.labels(camera_id).inc(len(frame.part))
                    yield frame.part

        finally:
            registry.remove(token_id, stop_event)

    return StreamingResponse(generate(), media_type=MEDIA_TYPE)


class TokenRequest(BaseModel):
    token: str


@router.post("/close_stream")
async def close_stream(request: Request, data: TokenRequest, user: AuthUser = Depends(current_user)):
    """Stop the viewers opened with ``data.token``. The token may already be expired, but it must
    carry a valid signature and belong to the calling user."""
    try:
        viewer = verify_viewer_token(data.token, "stream", verify_exp=False)
    except TokenError:
        raise HTTPException(status_code=400, detail="Invalid stream token")
    if viewer.user_id != user.id:
        raise HTTPException(status_code=403, detail="Not your stream")

    stopped = request.app.state.viewer_registry.stop(viewer.token_id)
    logger.info("Manual close: camera=%s token_id=%s viewers=%d", viewer.camera_id, viewer.token_id, stopped)
    return {"message": "Stream closed successfully", "stopped": stopped}
