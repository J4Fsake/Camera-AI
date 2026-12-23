"""Overlay websocket (P2-4): ``/ws/detections/{camera_id}?token=<stream token>``.

The browser draws the boxes itself on a canvas over the WebRTC/HLS video; this route relays the AI
worker's ``detections:<camera_id>`` Redis stream (see :mod:`app.services.detections_relay`).
Auth is the short-lived stream token of ``POST /cameras/{id}/stream-token`` (browsers cannot set
headers on a websocket), checked **before** ``accept()``: invalid, expired or another camera's token
→ close 4401 (uvicorn answers HTTP 403 on the wire). An open socket keeps running after the token
expires, like an open video stream.
"""

import logging

from fastapi import APIRouter, WebSocket

from app.core.logging import camera_id_var
from app.core.tokens import TokenError, verify_viewer_token
from app.services.detections_relay import serve_without_redis

logger = logging.getLogger(__name__)

router = APIRouter(tags=["Websocket"])

WS_CLOSE_UNAUTHORIZED = 4401


@router.websocket("/ws/detections/{camera_id}")
async def ws_detections(websocket: WebSocket, camera_id: str):
    camera_id_var.set(camera_id)
    try:
        verify_viewer_token(websocket.query_params.get("token"), "stream", camera_id)
    except TokenError as e:
        logger.info("Overlay websocket for camera %r refused: %s", camera_id, type(e).__name__)
        await websocket.close(code=WS_CLOSE_UNAUTHORIZED)
        return

    relay = getattr(websocket.app.state, "detections_relay", None)
    await websocket.accept()
    if relay is None:
        await serve_without_redis(websocket, camera_id)
    else:
        await relay.serve(websocket, camera_id)
    try:
        await websocket.close()
    except Exception:  # already closed by the client
        pass
