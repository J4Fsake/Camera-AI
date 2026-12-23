import os
import re
import secrets
from pathlib import Path
from typing import List

import cv2
import numpy as np
from pydantic import BaseModel
from fastapi.responses import FileResponse
from fastapi import APIRouter, Depends, Request, HTTPException, UploadFile, File, Form
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

from app.api.control import publish_control
from app.core.auth import CameraGuard, camera_guard, camera_owner
from app.messaging.schemas import embeddings_updated


from app.services.file_service import FileLoader
from app.core.config import SAVED_IMAGES_PATH, KNOWN_FACES_PATH
from app.core.storage import (
    WINDOWS_RESERVED_NAMES,
    bad_request_on_invalid_path,
    safe_join,
    validate_album_name,
    validate_camera_id,
    validate_day,
    validate_image_name,
)


router = APIRouter(tags=["Image"])

MAX_UPLOAD_FILES = 20
MAX_UPLOAD_BYTES = 5 * 1024 * 1024  # per file


class CameraIdRequest(BaseModel):
    camera_id: str


class ImageRequest(BaseModel):
    camera_id: str
    day: str
    image_name: str


class KnownFacesRequest(BaseModel):
    camera_id: str
    album_name: str
    image_name: str


def _zip_response(folder: Path, download_name: str) -> FileResponse:
    """Send ``folder``'s images as a per-request temp zip, deleted after the response is sent."""
    if not folder.is_dir():
        raise HTTPException(status_code=404, detail="File not found")

    zip_path = FileLoader.zip_images_to_temp(folder)

    return FileResponse(
        zip_path,
        media_type="application/zip",
        filename=download_name,
        background=BackgroundTask(os.remove, zip_path),
    )


@router.post("/image_days")
def list_image_days(data: CameraIdRequest, guard: CameraGuard = Depends(camera_guard)):
    guard.check(data.camera_id)
    with bad_request_on_invalid_path():
        cam_dir = safe_join(SAVED_IMAGES_PATH, validate_camera_id(data.camera_id))

    if not cam_dir.is_dir():
        return {"days": []}

    days = FileLoader.load_days(cam_dir)

    days.sort(reverse=True)

    return {"days": days}


@router.get("/get_images/{camera_id}/{day}")
def stream_images(day: str, camera_id: str = Depends(camera_owner)):
    with bad_request_on_invalid_path():
        folder = safe_join(SAVED_IMAGES_PATH, validate_camera_id(camera_id), validate_day(day))

    return _zip_response(folder, f"{camera_id}_{day}.zip")


@router.post("/images/delete")
def delete_image(data: ImageRequest, guard: CameraGuard = Depends(camera_guard)):
    guard.check(data.camera_id)
    with bad_request_on_invalid_path():
        file_path = safe_join(
            SAVED_IMAGES_PATH,
            validate_camera_id(data.camera_id),
            validate_day(data.day),
            validate_image_name(data.image_name),
        )

    if not file_path.is_file():
        raise HTTPException(status_code=404, detail="File not found")

    try:
        os.remove(file_path)
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Failed to delete file: {str(e)}"
        )

    return {
        "message": "Delete image file successfully"
    }


@router.post("/known_faces/albums")
def list_known_face_albums(data: CameraIdRequest, guard: CameraGuard = Depends(camera_guard)):
    guard.check(data.camera_id)
    with bad_request_on_invalid_path():
        camera_path = safe_join(KNOWN_FACES_PATH, validate_camera_id(data.camera_id))

    if not camera_path.is_dir():
        return {
            "albums": []
        }

    albums = [
        folder
        for folder in os.listdir(camera_path)
        if os.path.isdir(os.path.join(camera_path, folder))
    ]

    albums.sort()

    return {
        "albums": albums
    }


@router.get("/known_faces/images/{camera_id}/{album_name}")
def get_known_faces_images(album_name: str, camera_id: str = Depends(camera_owner)):
    with bad_request_on_invalid_path():
        folder = safe_join(
            KNOWN_FACES_PATH, validate_camera_id(camera_id), validate_album_name(album_name)
        )

    return _zip_response(folder, f"{camera_id}_{album_name}.zip")


def _sniff_image_ext(data: bytes):
    """Extension from the file's magic bytes (never from the client's filename/content type)."""
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    return None


def _safe_stem(filename) -> str:
    stem = Path(str(filename or "").replace("\\", "/")).name
    stem = os.path.splitext(stem)[0]
    stem = re.sub(r"[^\w\-]+", "_", stem).strip("_.")[:50]
    if not stem or stem.upper() in WINDOWS_RESERVED_NAMES:
        stem = f"face_{stem}" if stem else "face"
    return stem


def _unique_path(album_path: Path, stem: str, ext: str) -> Path:
    # Embeddings are saved as <stem>.npy, so the stem must be unique across extensions too.
    candidate = stem
    while any(album_path.glob(f"{candidate}.*")):
        candidate = f"{stem}_{secrets.token_hex(3)}"
    return album_path / f"{candidate}{ext}"


@router.post("/known_faces/upload")
async def upload_known_faces(
    request: Request,
    camera_id: str = Form(...),
    album_name: str = Form(...),
    files: List[UploadFile] = File(...),
    guard: CameraGuard = Depends(camera_guard),
):
    await run_in_threadpool(guard.check, camera_id)
    with bad_request_on_invalid_path():
        album_path = safe_join(
            KNOWN_FACES_PATH, validate_camera_id(camera_id), validate_album_name(album_name)
        )

    if not files:
        raise HTTPException(status_code=400, detail="No files uploaded")
    if len(files) > MAX_UPLOAD_FILES:
        raise HTTPException(
            status_code=400, detail=f"At most {MAX_UPLOAD_FILES} files per upload"
        )

    # Validate every file before writing any of them.
    accepted = []
    for file in files:
        data = await file.read(MAX_UPLOAD_BYTES + 1)
        if len(data) > MAX_UPLOAD_BYTES:
            raise HTTPException(
                status_code=413,
                detail=f"File {file.filename} is larger than {MAX_UPLOAD_BYTES // (1024 * 1024)}MB"
            )
        ext = _sniff_image_ext(data)
        if ext is None or cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR) is None:
            raise HTTPException(
                status_code=400,
                detail=f"File {file.filename} is not a JPEG/PNG image"
            )
        accepted.append((_safe_stem(file.filename), ext, data))

    album_path.mkdir(parents=True, exist_ok=True)

    for stem, ext, data in accepted:
        file_path = _unique_path(album_path, stem, ext)
        with open(file_path, "xb") as buffer:
            buffer.write(data)

    # Face Embedding (seconds of ONNX work: off the event loop, or every stream stalls meanwhile)
    face_embedding_service = request.app.state.face_embedding_service
    try:
        await run_in_threadpool(
            face_embedding_service.embedding,
            camera_id=camera_id,
            person_name=album_name
        )

        await run_in_threadpool(
            update_known_faces,
            request=request,
            camera_id=camera_id,
            person_name=album_name
        )
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Embedding failed: {str(e)}"
        )

    return {
        "message": "Upload known faces successfully"
    }


@router.post("/known_faces/delete")
def delete_known_faces(request: Request, data: KnownFacesRequest, guard: CameraGuard = Depends(camera_guard)):
    guard.check(data.camera_id)
    camera_id = data.camera_id
    album_name = data.album_name

    with bad_request_on_invalid_path():
        file_path = safe_join(
            KNOWN_FACES_PATH,
            validate_camera_id(camera_id),
            validate_album_name(album_name),
            validate_image_name(data.image_name),
        )

    if not file_path.is_file():
        raise HTTPException(status_code=404, detail="File not found")

    try:
        os.remove(file_path)
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Failed to delete file: {str(e)}"
        )
    
    # Reload Face Embedding
    face_embedding_service = request.app.state.face_embedding_service
    try:
        face_embedding_service.embedding(
            camera_id=camera_id,
            person_name=album_name
        )

        update_known_faces(
            request=request,
            camera_id=camera_id,
            person_name=album_name
        )
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Reload embedding failed: {str(e)}"
        )

    return {
        "message": "Delete known faces image file successfully"
    }


def update_known_faces(request: Request, camera_id: str, person_name: str):
    face_recognition_service = request.app.state.face_recognition_service
    camera_manager = request.app.state.camera_manager

    face_recognition_service.reload_one_person_embedding(camera_id, person_name)

    recorder = camera_manager.get(camera_id)  # offline camera: the cache is read on recorder creation
    if recorder is not None:
        recorder.update_embeddings()
    # AI worker (media_server mode): reloads the camera's .npy files from the shared volume.
    publish_control(request, embeddings_updated(camera_id))