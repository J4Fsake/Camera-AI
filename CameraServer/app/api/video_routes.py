import shutil
from typing import Optional
from pydantic import BaseModel
from fastapi.responses import FileResponse
from fastapi import APIRouter, HTTPException


from app.core.config import RECORDINGS_PATH
from app.core.storage import (
    InvalidPathError,
    bad_request_on_invalid_path,
    safe_join,
    validate_camera_id,
    validate_day,
    validate_video_filename,
)
from app.services.file_service import FileLoader


router = APIRouter(tags=["Video"])


class CameraIdRequest(BaseModel):
    camera_id: str


@router.post("/video_days")
def list_video_days(data: CameraIdRequest):
    with bad_request_on_invalid_path():
        cam_dir = safe_join(RECORDINGS_PATH, validate_camera_id(data.camera_id))

    if not cam_dir.is_dir():
        return {"days": []}

    days = FileLoader.load_days(cam_dir)

    days.sort(reverse=True)

    return {"days": days}


class VideoDayDetailRequest(BaseModel):
    camera_id: Optional[str] = None
    day: str


def _day_dir(camera_id: Optional[str], day: str):
    if camera_id is None:
        raise InvalidPathError("camera_id is required")
    return safe_join(RECORDINGS_PATH, validate_camera_id(camera_id), validate_day(day))


@router.post("/video_day_detail")
def video_day_detail(data: VideoDayDetailRequest):
    with bad_request_on_invalid_path():
        meta_path = _day_dir(data.camera_id, data.day) / "meta.json"

    if not meta_path.is_file():
        raise HTTPException(status_code=404, detail="No video data for this day")

    meta = FileLoader.read_json_file(meta_path)

    cleaned_data = FileLoader.clean_meta_data(meta)

    return {
        "date": data.day,
        "segments": cleaned_data
    }


@router.get("/play_video")
def play_video(camera_id: str, filename: str):
    """``filename`` is ``<YYYY-MM-DD>/record_HHMMSS.mp4`` (what the website sends).

    Starlette's FileResponse answers HTTP Range requests, so the browser can seek.
    """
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
def delete_video(data: VideoDayDetailRequest):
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

    return {
        "message": "Delete video folder successfully"
    }
