"""Recorded-video index and playback URLs (P2-5), same answers in both pipeline modes.

``GET /cameras/{id}/recordings?from=&to=`` -> the time spans that have video (and which mode the server
records in); ``GET /cameras/{id}/playback-url?start=&duration=`` -> a URL for ``<video src>`` that
plays from ``start``. Both need the user's JWT and ownership of the camera. See
:mod:`app.services.playback_service`.
"""

from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from app.core.auth import AuthUser, camera_owner, current_user
from app.core.config import settings
from app.core.storage import bad_request_on_invalid_path
from app.services.mediamtx_client import MediaMTXUnavailable, to_rfc3339
from app.services.playback_service import (
    PlaybackService,
    plan_to_json,
    public_playback_base,
    span_to_json,
)

router = APIRouter(tags=["Recordings"])


def get_playback_service(request: Request) -> PlaybackService:
    service = getattr(request.app.state, "playback_service", None)
    if service is None:
        service = PlaybackService(settings)
        request.app.state.playback_service = service
    return service


def _aware(value: Optional[datetime], name: str) -> Optional[datetime]:
    if value is not None and value.tzinfo is None:
        raise HTTPException(status_code=400, detail=f"{name} needs a UTC offset (e.g. 2026-12-23T00:00:00+07:00 or ...Z)")
    return value


@router.get("/cameras/{camera_id}/recordings")
def list_recordings(
    camera_id: str = Depends(camera_owner),
    service: PlaybackService = Depends(get_playback_service),
    from_: Optional[datetime] = Query(None, alias="from", description="RFC 3339, with offset"),
    to: Optional[datetime] = Query(None, description="RFC 3339, with offset"),
):
    """Time spans with recorded video inside ``[from, to]`` (both optional), oldest first.

    ``mode`` says where playback comes from (``media_server`` or ``legacy_ws``); the website does not
    need to know, it only passes the answer's spans on to ``/playback-url``. Spans are merged across
    segment boundaries and gaps shorter than 2 s.
    """
    start, end = _aware(from_, "from"), _aware(to, "to")
    if start and end and end <= start:
        raise HTTPException(status_code=400, detail="to must be after from")
    try:
        with bad_request_on_invalid_path():
            spans = service.ranges(camera_id, start, end)
    except MediaMTXUnavailable as exc:
        raise HTTPException(status_code=502, detail=f"Playback server unavailable: {exc}")
    return {
        "camera_id": camera_id,
        "mode": service.mode,
        "from": to_rfc3339(start) if start else None,
        "to": to_rfc3339(end) if end else None,
        "ranges": [span_to_json(s) for s in spans],
        "chunk_max_seconds": settings.playback_chunk_max_seconds,
    }


@router.get("/cameras/{camera_id}/playback-url")
def playback_url(
    request: Request,
    start: datetime = Query(..., description="RFC 3339, with offset"),
    duration: Optional[float] = Query(None, gt=0, description="seconds; capped by PLAYBACK_CHUNK_MAX_SECONDS"),
    camera_id: str = Depends(camera_owner),
    user: AuthUser = Depends(current_user),
    service: PlaybackService = Depends(get_playback_service),
):
    """URL (with a short-lived playback token) that plays ``duration`` seconds from ``start``.

    ``url`` is absolute (``media_server``: MediaMTX playback server) or a path on this API
    (``legacy_ws``: ``/play_video``). ``start`` in the answer is the instant the media shown at
    ``offset_seconds`` corresponds to: it is later than the request when the request fell into a gap
    (the next recording is served). The URL never covers more than the recording it starts in, so the
    browser asks again for the next chunk when the video ends.
    """
    start = _aware(start, "start")
    base = public_playback_base(settings, request.url.scheme, request.url.hostname)
    try:
        with bad_request_on_invalid_path():
            plan = service.playback_url(camera_id, user.id, start, duration, base)
    except MediaMTXUnavailable as exc:
        raise HTTPException(status_code=502, detail=f"Playback server unavailable: {exc}")
    return plan_to_json(plan, camera_id)
