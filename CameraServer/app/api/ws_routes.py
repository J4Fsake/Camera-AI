import asyncio
import json
import logging
import time
from dataclasses import dataclass
from typing import Optional
from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from starlette.concurrency import run_in_threadpool

from app.core.auth import AuthUnavailable
from app.core.config import settings
from app.core.logging import camera_id_var
from app.core.metrics import FRAMES_RECEIVED
from app.services.camera_service import CameraNotFound, ManagerClosed

logger = logging.getLogger(__name__)

router = APIRouter(tags=["Websocket"])

# Close codes used before accept(). Starlette/uvicorn turn a pre-accept close into an HTTP 403
# handshake rejection on the wire; the in-process TestClient reports the code itself.
WS_CLOSE_UNAUTHORIZED = 4401
WS_CLOSE_UNAVAILABLE = 4503
WS_CLOSE_MEDIA_SERVER = 4410   # PIPELINE_MODE=media_server: cameras publish RTSP/WHIP to MediaMTX instead
# After accept():
WS_CLOSE_NOT_FOUND = 4404      # camera row disappeared between the token check and recorder creation
WS_CLOSE_REPLACED = 4409       # a newer connection for the same camera took over (one ingest per camera)
WS_CLOSE_GOING_AWAY = 1001     # server shutting down
WS_CLOSE_INTERNAL = 1011       # recorder could not be created (model / storage error)


@dataclass(eq=False)
class IngestSession:
    """One camera websocket. ``replaced`` is set when a newer connection for the camera takes over."""
    websocket: WebSocket
    replaced: bool = False


# Strong references to fire-and-forget close tasks (asyncio keeps only weak ones).
_close_tasks: "set[asyncio.Task]" = set()


async def _close_replaced(websocket: WebSocket) -> None:
    try:
        await websocket.close(code=WS_CLOSE_REPLACED, reason="replaced by a newer connection")
    except Exception:  # already closed / half-open: nothing else to do
        pass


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

    # media_server mode (P2-2): the AI runs in the worker on MediaMTX's stream; no JPEG ingest here.
    if settings.pipeline_mode == "media_server":
        logger.warning("Camera %r: websocket ingest refused (PIPELINE_MODE=media_server, publish to MediaMTX)",
                       camera_id)
        await websocket.close(code=WS_CLOSE_MEDIA_SERVER)
        return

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

    # Recorder creation queries Supabase and loads the models (seconds): never on the event loop.
    session = IngestSession(websocket)
    recorder = old = None
    for _ in range(3):  # retry if the recorder was evicted between get_or_create and connect
        try:
            candidate = await asyncio.to_thread(camera_manager.get_or_create, camera_id)
        except CameraNotFound:
            logger.warning("Camera %s: not found, closing websocket", camera_id)
            await websocket.close(code=WS_CLOSE_NOT_FOUND)
            return
        except ManagerClosed:
            await websocket.close(code=WS_CLOSE_GOING_AWAY)
            return
        except Exception:
            logger.exception("Camera %s: cannot create recorder", camera_id)
            await websocket.close(code=WS_CLOSE_INTERNAL)
            return
        recorder, old = camera_manager.connect(camera_id, session)
        if recorder is candidate:
            break
        recorder = None
    if recorder is None:
        await websocket.close(code=WS_CLOSE_INTERNAL)
        return

    if old is not None:
        old.replaced = True
        logger.warning("Camera %s: new ingest connection replaces the previous one", camera_id)
        task = asyncio.create_task(_close_replaced(old.websocket))
        _close_tasks.add(task)
        task.add_done_callback(_close_tasks.discard)

    logger.info("Camera connected: %s", camera_id)

    try:
        while True:
            msg = await websocket.receive()
            if session.replaced:
                break
            if msg.get("type") == "websocket.receive":
                if "bytes" in msg and msg["bytes"] is not None:
                    # Raw JPEG straight into the drop-oldest queue; the worker decodes what it keeps.
                    FRAMES_RECEIVED.labels(camera_id).inc()
                    recorder.push_frame(msg["bytes"], time.time())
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
        # Finalizes the segment (recorder → IDLE) unless a newer connection already took over.
        camera_manager.disconnect(camera_id, session)
        logger.info("Camera disconnected: %s%s", camera_id, " (replaced)" if session.replaced else "")
