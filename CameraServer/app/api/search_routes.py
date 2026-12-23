"""Natural-language event search and tokenized snapshots (P5-1).

``POST /events/search`` (user JWT) turns a question into a filter with Claude and returns the user's
matching events; ``GET /cameras/{id}/snapshot/{day}/{name}?token=`` serves one snapshot to an
``<img>`` with a short-lived ``snapshot`` token (issued only inside search results for cameras the
user owns). See :mod:`app.ai_search.search_service`.
"""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from app.ai_search.search_service import EventSearchService, SearchError
from app.core.auth import AuthUser, current_user
from app.core.config import SAVED_IMAGES_PATH, settings
from app.core.storage import (
    bad_request_on_invalid_path, safe_join, validate_camera_id, validate_day, validate_image_name,
)
from app.core.tokens import TokenError, WrongCameraError, verify_viewer_token

router = APIRouter(tags=["Search"])


class SearchRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=2000)
    # IANA name of the browser's timezone (Intl.DateTimeFormat().resolvedOptions().timeZone).
    timezone: Optional[str] = Field(default=None, max_length=64)
    limit: Optional[int] = Field(default=None, ge=1, le=100)


def get_search_service(request: Request) -> EventSearchService:
    service = getattr(request.app.state, "event_search", None)
    if service is None:
        service = EventSearchService(settings)
        request.app.state.event_search = service
    return service


@router.post("/events/search")
def search_events(
    body: SearchRequest,
    user: AuthUser = Depends(current_user),
    service: EventSearchService = Depends(get_search_service),
):
    """Events of the caller's own cameras that match a question such as "ai vào khu kho sau 10 giờ tối tuần trước?".

    The answer carries the understood ``filter`` (so the UI can show it), ``notes``, ``results`` (each with
    a tokenized ``snapshot_url`` and the data for the playback link) and the Claude ``usage``.
    """
    try:
        return service.search(user.id, body.query, timezone_name=body.timezone, limit=body.limit)
    except SearchError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail) from None


@router.get("/cameras/{camera_id}/snapshot/{day}/{name}")
def snapshot(camera_id: str, day: str, name: str, token: Optional[str] = Query(None)):
    """One intrusion snapshot, authorized by a ``snapshot`` token bound to ``camera_id`` (an ``<img>``
    cannot send the Authorization header)."""
    with bad_request_on_invalid_path():
        validate_camera_id(camera_id)
        path = safe_join(SAVED_IMAGES_PATH, camera_id, validate_day(day), validate_image_name(name))
    try:
        verify_viewer_token(token, "snapshot", camera_id)
    except WrongCameraError:
        raise HTTPException(status_code=403, detail="Token is not valid for this camera") from None
    except TokenError:
        raise HTTPException(status_code=401, detail="Invalid or expired snapshot token") from None
    if not path.is_file():
        raise HTTPException(status_code=404, detail="File not found")
    return FileResponse(path, headers={"Cache-Control": "private, max-age=300"})
