import cv2
import json
import numpy as np
from fastapi import APIRouter, WebSocket, WebSocketDisconnect

router = APIRouter(tags=["Websocket"])


@router.websocket("/ws_camera/{camera_id}")
async def ws_camera_endpoint(websocket: WebSocket, camera_id: str):
    app = websocket.app
    camera_manager = app.state.camera_manager
    verbose = app.state.verbose

    await websocket.accept()
    recorder = camera_manager.get_or_create(camera_id)
    
    if verbose:
        print(f"[WS] Camera connected: {camera_id}")

    try:
        while True:
            msg = await websocket.receive()
            if msg.get("type") == "websocket.receive":
                if "bytes" in msg and msg["bytes"] is not None:
                    frame_bytes = msg["bytes"]
                    try:
                        arr = np.frombuffer(frame_bytes, dtype=np.uint8)
                        frame = cv2.imdecode(arr, cv2.IMREAD_COLOR)
                        if frame is not None:
                            recorder.push_frame(frame)
                    except Exception as e:
                        if verbose:
                            print(f"[WS:{camera_id}] decode error: {e}")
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
        if verbose:
            print(f"[WS] Camera websocket disconnect: {camera_id}")
    except Exception as e:
        if verbose:
            print(f"[WS] Camera {camera_id} exception: {e}")
    finally:
        if verbose:
            print(f"[WS] Camera disconnected: {camera_id}")