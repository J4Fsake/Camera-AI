from pydantic import BaseModel
from fastapi import APIRouter, Depends, Request

from app.core.auth import CameraGuard, camera_guard

router = APIRouter(tags=["Restricted_Zones"])


class CameraIdRequest(BaseModel):
    camera_id: str


@router.post("/update_zone")
def reload_zones(request: Request, data: CameraIdRequest, guard: CameraGuard = Depends(camera_guard)):
    # Sync route (threadpool): the owner check and the zone reload both query Supabase.
    camera_id = guard.check(data.camera_id)

    zone_service = request.app.state.restricted_zone_service
    camera_manager = request.app.state.camera_manager

    zone_service.load_zones(camera_id)

    # Offline camera: the cache above is enough, a recorder reads it when the camera connects.
    recorder = camera_manager.get(camera_id)
    if recorder is not None:
        recorder.update_zones()

    return {"status": "ok", "live": recorder is not None}
