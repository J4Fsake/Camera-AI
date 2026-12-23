from pydantic import BaseModel
from fastapi import APIRouter, Depends, Request
from starlette.concurrency import run_in_threadpool

from app.core.auth import CameraGuard, camera_guard

router = APIRouter(tags=["Restricted_Zones"])


class CameraIdRequest(BaseModel):
    camera_id: str


@router.post("/update_zone")
async def reload_zones(request: Request, data: CameraIdRequest, guard: CameraGuard = Depends(camera_guard)):
    camera_id = await run_in_threadpool(guard.check, data.camera_id)

    zone_service = request.app.state.restricted_zone_service
    camera_manager = request.app.state.camera_manager

    zone_service.load_zones(camera_id)

    recorder = camera_manager.get_or_create(camera_id)

    recorder.update_zones()

    return {"status": "ok"}
