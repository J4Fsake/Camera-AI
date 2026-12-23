import cv2
import json
import logging
import numpy as np
from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.core.metrics import FRAMES_DROPPED, FRAMES_RECEIVED, stage_timer

logger = logging.getLogger(__name__)

router = APIRouter(tags=["Websocket"])


@router.websocket("/ws_camera/{camera_id}")
async def ws_camera_endpoint(websocket: WebSocket, camera_id: str):
    app = websocket.app
    camera_manager = app.state.camera_manager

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