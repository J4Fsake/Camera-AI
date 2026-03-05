import os
import shutil
from typing import List
from pydantic import BaseModel
from fastapi.responses import StreamingResponse
from fastapi import APIRouter, Request, HTTPException, BackgroundTasks, UploadFile, File, Form


from app.services.file_service import FileLoader
from app.utils.helper import Helper
from app.core.config import SAVED_IMAGES_PATH, KNOWN_FACES_PATH


router = APIRouter(tags=["Image"])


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
    

@router.post("/image_days")
def list_image_days(data: CameraIdRequest):
    camera_id = data.camera_id

    cam_dir = os.path.join(SAVED_IMAGES_PATH, camera_id)
    
    if not FileLoader.isExist(cam_dir): return {"days": []}
    
    days = FileLoader.load_days(cam_dir)

    days.sort(reverse=True)

    return {"days": days}


@router.get("/get_images/{camera_id}/{day}")
def stream_images(camera_id: str, day: str, background_tasks: BackgroundTasks):
    folder = os.path.join(SAVED_IMAGES_PATH, camera_id, day)
    zip_path = FileLoader.zip_folder(folder)

    if not os.path.exists(zip_path):
        raise HTTPException(status_code=404, detail="File not found")

    def file_iterator():
        with open(zip_path, "rb") as f:
            while chunk := f.read(1024 * 1024):
                yield chunk

    background_tasks.add_task(os.remove, zip_path)

    headers = {
        "Content-Disposition": f'attachment; filename="{camera_id}_{day}.zip"'
    }

    return StreamingResponse(file_iterator(), media_type="application/zip", headers=headers)


@router.post("/images/delete")
def delete_image(data: ImageRequest):
    camera_id = data.camera_id
    day = data.day
    image_name = data.image_name

    safe_day = Helper.datetime_safe(day)

    file_path = os.path.join(SAVED_IMAGES_PATH, camera_id, safe_day, image_name)

    if not FileLoader.isExist(file_path):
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
def list_known_face_albums(data: CameraIdRequest):
    camera_id = data.camera_id

    camera_path = os.path.join(KNOWN_FACES_PATH, camera_id)

    if not FileLoader.isExist(camera_path):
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
def get_known_faces_images(camera_id: str, album_name: str, background_tasks: BackgroundTasks):
    folder = os.path.join(KNOWN_FACES_PATH, camera_id, album_name)
    zip_path = FileLoader.zip_folder(folder)

    if not os.path.exists(zip_path):
        raise HTTPException(status_code=404, detail="File not found")

    def file_iterator():
        with open(zip_path, "rb") as f:
            while chunk := f.read(1024 * 1024):
                yield chunk

    background_tasks.add_task(os.remove, zip_path)

    headers = {
        "Content-Disposition": f'attachment; filename="{camera_id}_{album_name}.zip"'
    }

    return StreamingResponse(file_iterator(), media_type="application/zip", headers=headers)


@router.post("/known_faces/upload")
async def upload_known_faces(
    request: Request,
    camera_id: str = Form(...),
    album_name: str = Form(...),
    files: List[UploadFile] = File(...)
):
    if not files:
        raise HTTPException(status_code=400, detail="No files uploaded")

    album_path = os.path.join(KNOWN_FACES_PATH, camera_id, album_name)
    os.makedirs(album_path, exist_ok=True)

    saved_files = []

    for file in files:
        if not file.content_type.startswith("image/"):
            raise HTTPException(
                status_code=400,
                detail=f"File {file.filename} is not an image"
            )

        file_path = os.path.join(album_path, file.filename)

        with open(file_path, "wb") as buffer:
            shutil.copyfileobj(file.file, buffer)

        saved_files.append(file.filename)

    # Face Embedding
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
            detail=f"Embedding failed: {str(e)}"
        )

    return {
        "message": "Upload known faces successfully"
    }


@router.post("/known_faces/delete")
def delete_known_faces(request: Request, data: KnownFacesRequest):
    camera_id = data.camera_id
    album_name = data.album_name
    image_name = data.image_name

    file_path = os.path.join(KNOWN_FACES_PATH, camera_id, album_name, image_name)

    if not FileLoader.isExist(file_path):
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

    recorder = camera_manager.get_or_create(camera_id)

    recorder.update_embeddings()