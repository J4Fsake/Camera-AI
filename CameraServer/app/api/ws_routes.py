import cv2
import json
import logging
import numpy as np
from typing import Optional
from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from starlette.concurrency import run_in_threadpool

from app.core.auth import AuthUnavailable
from app.core.logging import camera_id_var

from app.core.metrics import FRAMES_DROPPED, FRAMES_RECEIVED, stage_timer

logger = logging.getLogger(__name__)

router = APIRouter(tags=["Websocket"])

# Close codes used before accept(). Starlette/uvicorn turn a pre-accept close into an HTTP 403
# handshake rejection on the wire; the in-process TestClient reports the code itself.
WS_CLOSE_UNAUTHORIZED = 4401
WS_CLOSE_UNAVAILABLE = 4503


def _device_token(websocket: WebSocket) -> Optional[str]:
    """``Authorization: Bearer <device token>``; ``?token=`` as a fallback for clients without headers."""
    auth = websocket.headers.get("authorization", "")
    scheme, _, value = auth.partition(" ")
    if scheme.lower() == "bearer" and value.strip():
        return value.strip()
    return websocket.query_params.get("token") or None


@router.websocket("/ws_camera/{camera_id}")
async def ws_camera_endpoint(websocket: WebSocket, camera_id: str):
    camera_id_var.set(camera_id)  # tags this connection's log lines (the task owns its own context)
    app = websocket.app
    camera_manager = app.state.camera_manager
    access = app.state.camera_access

    # Authenticate BEFORE accept(): a bad token never gets a recorder (no model loading, no threads).
    try:
        ok = await run_in_threadpool(access.verify_device_token, camera_id, _device_token(websocket))
    except AuthUnavailable:
        await websocket.close(code=WS_CLOSE_UNAVAILABLE)
        return
    if not ok:
        logger.warning("Camera %r: rejected websocket (bad or missing device token)", camera_id)
        await websocket.close(code=WS_CLOSE_UNAUTHORIZED)
        return

    await websocket.accept()
    recorder = camera_manager.get_or_create(camera_id)

    logger.info("Camera connected: %s", camera_id)

    try:
        while True:
            msg = await websocket.receive()
            if msg.get("type") == "websocket.receive":
                if "bytes" in msg and msg["bytes"] is not None:
                    frame_bytes = msg["bytes"]
                    FRAMES_RECEIVED.labels(camera_id).inc()
                    try:
                        with stage_timer("decode"):
                            arr = np.frombuffer(frame_bytes, dtype=np.uint8)
                            frame = cv2.imdecode(arr, cv2.IMREAD_COLOR)
                        if frame is not None:
                            recorder.push_frame(frame)
                        else:
                            FRAMES_DROPPED.labels(camera_id, "decode").inc()
                    except Exception as e:
                        FRAMES_DROPPED.labels(camera_id, "decode").inc()
                        logger.warning("Camera %s: frame decode error: %s", camera_id, e)
                elif "text" in msg and msg["text"] is not None:
                    try:
                        data = json.loads(msg["text"])
                        if isinstance(data, dict) and data.get("type") == "hello":
                            recorder.camera_info = data.get("camera_info", {})
                    except Exception:
                        pass
            elif msg.get("type") == "websocket.disconnect":
                break
    except WebSocketDisconnect:
        logger.info("Camera websocket disconnect: %s", camera_id)
    except Exception as e:
        logger.exception("Camera %s websocket error: %s", camera_id, e)
    finally:
        logger.info("Camera disconnected: %s", camera_id)