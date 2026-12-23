from fastapi import APIRouter, Request, HTTPException
from fastapi.responses import StreamingResponse
import asyncio
import logging
from app.core.metrics import MJPEG_BYTES_SENT, MJPEG_FRAMES_SENT, MJPEG_VIEWERS
from pydantic import BaseModel

logger = logging.getLogger(__name__)

router = APIRouter(tags=["Streaming"])

@router.get("/video_stream")
async def video_feed(request: Request, token: str, camera_id: str):
    app = request.app
    active_tokens = app.state.active_tokens
    active_tokens_lock = app.state.active_tokens_lock
    token_stop_events = app.state.token_stop_events
    token_events_lock = app.state.token_events_lock
    camera_manager = app.state.camera_manager

    with active_tokens_lock:
        if token not in active_tokens:
            raise HTTPException(status_code=403, detail="Unauthorized")
        
        active_tokens[token] += 1
        current_conn_count = active_tokens[token]

    logger.info("Viewer connected: token=%s... camera=%s connections=%d", token[:8], camera_id, current_conn_count)

    # Create Stop event for close stream
    stop_event = asyncio.Event()
    with token_events_lock:
        token_stop_events.setdefault(token, set()).add(stop_event)

    # ensure recorder exists
    recorder = camera_manager.get_or_create(camera_id)

    async def generate():
        MJPEG_VIEWERS.labels(camera_id).inc()
        try:
            gen = recorder.generate_frames()
            # gen is a synchronous generator yielding bytes; iterate it in async function
            for frame in gen:
                # check stop_event set (manual close)
                if stop_event.is_set():
                    logger.info("Stream stopped: token=%s...", token[:8])
                    break

                # check client disconnect
                if await request.is_disconnected():
                    logger.info("Viewer disconnected: token=%s... camera=%s", token[:8], camera_id)
                    break

                MJPEG_FRAMES_SENT.labels(camera_id).inc()
                MJPEG_BYTES_SENT.labels(camera_id).inc(len(frame))
                yield frame

        finally:
            MJPEG_VIEWERS.labels(camera_id).dec()
            # remove the event from mapping
            with token_events_lock:
                evs = token_stop_events.get(token)
                if evs:
                    evs.discard(stop_event)
                    if len(evs) == 0:
                        token_stop_events.pop(token, None)

            # decrement connection count safely
            with active_tokens_lock:
                if token in active_tokens:
                    active_tokens[token] -= 1
                    if active_tokens[token] <= 0:
                        # delete token record
                        del active_tokens[token]
                        logger.debug("Token %s... removed, active tokens: %d", token[:8], len(active_tokens))
                else:
                    # token already removed by manual close — ok, ignore
                    logger.debug("Token %s... already removed before final decrement", token[:8])

    return StreamingResponse(generate(), media_type="multipart/x-mixed-replace; boundary=frame")
    

class TokenRequest(BaseModel):
    token: str


@router.post("/close_stream")
def close_stream(request: Request, data: TokenRequest):
    app = request.app
    active_tokens = app.state.active_tokens
    active_tokens_lock = app.state.active_tokens_lock
    token_events_lock = app.state.token_events_lock
    token_stop_events = app.state.token_stop_events

    token = data.token

    with token_events_lock:
        evs = token_stop_events.get(token)
        if evs:
            for ev in list(evs):
                try:
                    loop = asyncio.get_event_loop()
                except RuntimeError:
                    loop = None
                if loop and loop.is_running():
                    loop.call_soon_threadsafe(ev.set)
                else:
                    try:
                        ev.set()
                    except Exception:
                        pass

    with active_tokens_lock:
        if token not in active_tokens:
            return {"message": "Token not active or already closed", "active_tokens": len(active_tokens)}

        active_tokens[token] -= 1
        logger.info("Manual close: token=%s... connections=%d", token[:8], active_tokens[token])

        if active_tokens[token] <= 0:
            del active_tokens[token]
            logger.debug("Token %s... removed manually, active tokens: %d", token[:8], len(active_tokens))

    return {"message": "Stream closed successfully", "active_tokens": len(active_tokens)}