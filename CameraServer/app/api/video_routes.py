import os
import shutil
from typing import Optional
from pydantic import BaseModel
from fastapi.responses import FileResponse
from fastapi import APIRouter, HTTPException


from app.utils.helper import Helper
from app.core.config import RECORDINGS_PATH
from app.services.file_service import FileLoader


router = APIRouter(tags=["Video"])


class CameraIdRequest(BaseModel):
    camera_id: str


@router.post("/video_days")
def list_video_days(data: CameraIdRequest):
    camera_id = data.camera_id

    cam_dir = os.path.join(RECORDINGS_PATH, camera_id)
    
    if not FileLoader.isExist(cam_dir): return {"days": []}
    
    days = FileLoader.load_days(cam_dir)

    days.sort(reverse=True)

    return {"days": days}


class VideoDayDetailRequest(BaseModel):
    camera_id: Optional[str] = None
    day: str


@router.post("/video_day_detail")
def video_day_detail(data: VideoDayDetailRequest):
    camera_id = data.camera_id
    day = data.day

    meta_path = os.path.join(RECORDINGS_PATH, camera_id, day, "meta.json")

    if not FileLoader.isExist(meta_path):
        raise HTTPException(status_code=404, detail="No video data for this day")
    
    data = FileLoader.read_json_file(meta_path)

    cleaned_data = FileLoader.clean_meta_data(data)

    return {
        "date": day,
        "segments": cleaned_data
    }


@router.get("/play_video")
def play_video(camera_id: str, filename: str):
    filepath = os.path.join(RECORDINGS_PATH, camera_id, Helper.datetime_safe(filename))
    
    if not FileLoader.isExist(filepath):
        raise HTTPException(status_code=404, detail="File not found")

    return FileResponse(filepath, media_type="video/mp4")


@router.post("/videos/delete")
def delete_video(data: VideoDayDetailRequest):
    camera_id = data.camera_id
    day = data.day

    safe_day = Helper.datetime_safe(day)

    folder_path = os.path.join(RECORDINGS_PATH, camera_id, safe_day)

    if not FileLoader.isExist(folder_path):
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