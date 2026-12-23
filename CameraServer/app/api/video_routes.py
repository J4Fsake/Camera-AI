import shutil
from typing import Optional
from pydantic import BaseModel
from fastapi.responses import FileResponse
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials

from app.core.auth import CameraGuard, authenticate_bearer, bearer_scheme, camera_guard
from app.core.tokens import TokenError, WrongCameraError, verify_viewer_token

from app.core.config import RECORDINGS_PATH
from app.core.storage import (
    InvalidPathError,
    bad_request_on_invalid_path,
    safe_join,
    validate_camera_id,
    validate_day,
    validate_video_filename,
)
from app.services import recording_catalog


router = APIRouter(tags=["Video"])


class CameraIdRequest(BaseModel):
    camera_id: str


@router.post("/video_days")
def list_video_days(data: CameraIdRequest, guard: CameraGuard = Depends(camera_guard)):
    guard.check(data.camera_id)
    with bad_request_on_invalid_path():
        cam_dir = safe_join(RECORDINGS_PATH, validate_camera_id(data.camera_id))

    return {"days": recording_catalog.list_days(cam_dir)}


class VideoDayDetailRequest(BaseModel):
    camera_id: Optional[str] = None
    day: str


def _day_dir(camera_id: Optional[str], day: str):
    if camera_id is None:
        raise InvalidPathError("camera_id is required")
    return safe_join(RECORDINGS_PATH, validate_camera_id(camera_id), validate_day(day))


@router.post("/video_day_detail")
def video_day_detail(data: VideoDayDetailRequest, guard: CameraGuard = Depends(camera_guard)):
    """Finished segments of one day, oldest first: ``recordings`` table rows merged with the day's
    ``meta.json`` (older data, or the table not migrated / unreachable). Each segment has ``file``,
    full ``started_at``/``ended_at`` timestamps (ISO 8601 with offset), ``duration_ms``, and the legacy
    server-local ``start``/``end`` (``HH:MM:SS``)."""
    guard.check(data.camera_id)
    with bad_request_on_invalid_path():
        day_dir = _day_dir(data.camera_id, data.day)

    segments = recording_catalog.day_segments(data.camera_id, data.day, day_dir)
    if segments is None:
        raise HTTPException(status_code=404, detail="No video data for this day")

    return {
        "date": data.day,
        "segments": segments
    }


def _authorize_playback(
    request: Request, camera_id: str, token: Optional[str], credentials: Optional[HTTPAuthorizationCredentials]
) -> None:
    if token:
        try:
            verify_viewer_token(token, "playback", camera_id)
        except WrongCameraError:
            raise HTTPException(status_code=403, detail="Token is not valid for this camera")
        except TokenError:
            raise HTTPException(status_code=401, detail="Invalid or expired playback token")
        return
    if credentials is None or not credentials.credentials:
        raise HTTPException(status_code=401, detail="Not authenticated", headers={"WWW-Authenticate": "Bearer"})
    user = authenticate_bearer(credentials.credentials)
    request.app.state.camera_access.authorize(user, camera_id)


@router.get("/play_video")
def play_video(
    request: Request,
    camera_id: str,
    filename: str,
    token: Optional[str] = None,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
):
    """``filename`` is ``<YYYY-MM-DD>/record_HHMMSS.mp4`` (what the website sends).

    Auth: ``?token=`` from ``POST /cameras/{id}/playback-token`` (for ``<video src>``), or the
    user's ``Authorization: Bearer`` JWT. Starlette's FileResponse answers HTTP Range requests,
    so the browser can seek.
    """
    _authorize_playback(request, camera_id, token, credentials)
    with bad_request_on_invalid_path():
        day, sep, name = filename.replace("\\", "/").partition("/")
        if not sep:
            raise InvalidPathError("filename must be <YYYY-MM-DD>/record_HHMMSS.mp4")
        filepath = safe_join(
            RECORDINGS_PATH,
            validate_camera_id(camera_id),
            validate_day(day),
            validate_video_filename(name),
        )

    if not filepath.is_file():
        raise HTTPException(status_code=404, detail="File not found")

    return FileResponse(filepath, media_type="video/mp4")


@router.post("/videos/delete")
def delete_video(data: VideoDayDetailRequest, guard: CameraGuard = Depends(camera_guard)):
    guard.check(data.camera_id)
    with bad_request_on_invalid_path():
        folder_path = _day_dir(data.camera_id, data.day)

    if not folder_path.is_dir():
        raise HTTPException(status_code=404, detail="Folder not found")

    try:
        shutil.rmtree(folder_path)
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Failed to delete folder: {str(e)}"
        )
    recording_catalog.delete_day_rows(data.camera_id, data.day)

    return {
        "message": "Delete video folder successfully"
    }
