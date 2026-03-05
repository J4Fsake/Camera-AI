from fastapi import APIRouter, Request, HTTPException
from fastapi.responses import StreamingResponse
import asyncio
from pydantic import BaseModel

router = APIRouter(tags=["Streaming"])

@router.get("/video_stream")
async def video_feed(request: Request, token: str, camera_id: str):
    app = request.app
    active_tokens = app.state.active_tokens
    active_tokens_lock = app.state.active_tokens_lock
    token_stop_events = app.state.token_stop_events
    token_events_lock = app.state.token_events_lock
    camera_manager = app.state.camera_manager
    verbose = app.state.verbose

    with active_tokens_lock:
        if token not in active_tokens:
            raise HTTPException(status_code=403, detail="Unauthorized")
        
        active_tokens[token] += 1
        current_conn_count = active_tokens[token]

    if verbose:
        print(f"[INFO] Token {token} connected by camera={camera_id}. Total connections: {current_conn_count}")

    # Create Stop event for close stream
    stop_event = asyncio.Event()
    with token_events_lock:
        token_stop_events.setdefault(token, set()).add(stop_event)

    # ensure recorder exists
    recorder = camera_manager.get_or_create(camera_id)

    async def generate():
        try:
            gen = recorder.generate_frames()
            # gen is a synchronous generator yielding bytes; iterate it in async function
            for frame in gen:
                # check stop_event set (manual close)
                if stop_event.is_set():
                    if verbose:
                        print(f"[STOP] Token {token} stop stream")
                    break

                # check client disconnect
                if await request.is_disconnected():
                    if verbose:
                        print(f"[INFO] Client disconnected for token={token} camera={camera_id}")
                    break

                yield frame

        finally:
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
                        if verbose:
                            print(f"[CLEANUP] Token {token} removed. Active tokens: {len(active_tokens)}")
                else:
                    # token already removed by manual close — ok, ignore
                    if verbose:
                        print(f"[CLEANUP] Token {token} not found on final decrement (already removed)")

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
    verbose = app.state.verbose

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
        if verbose:
            print(f"[MANUAL CLOSE] Token {token} -1 → {active_tokens[token]}")

        if active_tokens[token] <= 0:
            del active_tokens[token]
            if verbose:
                print(f"[MANUAL CLEANUP] Token {token} removed manually. Active tokens: {len(active_tokens)}")

    return {"message": "Stream closed successfully", "active_tokens": len(active_tokens)}