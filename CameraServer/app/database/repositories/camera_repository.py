from datetime import datetime, timezone
from typing import Optional

from app.database.supabase_client import supabase


class CameraRepository:
    @staticmethod
    def get_owner_id(camera_id: str) -> Optional[str]:
        """``cameras.user_id`` of the camera, or ``None`` if the camera does not exist."""
        response = (
            supabase
            .table("cameras")
            .select("user_id")
            .eq("id", camera_id)
            .limit(1)
            .execute()
        )
        rows = response.data or []
        if not rows:
            return None
        return rows[0].get("user_id")

    @staticmethod
    def get_device_token_hash(camera_id: str) -> Optional[str]:
        """SHA-256 hex of the camera's device token; ``None`` if no camera or no token yet."""
        response = (
            supabase
            .table("cameras")
            .select("device_token_hash")
            .eq("id", camera_id)
            .limit(1)
            .execute()
        )
        rows = response.data or []
        if not rows:
            return None
        return rows[0].get("device_token_hash")

    @staticmethod
    def set_device_token_hash(camera_id: str, token_hash: str) -> bool:
        """Store a new device token hash (replacing the old one). Returns False if no such camera."""
        response = (
            supabase
            .table("cameras")
            .update({
                "device_token_hash": token_hash,
                "device_token_created_at": datetime.now(timezone.utc).isoformat(),
            })
            .eq("id", camera_id)
            .execute()
        )
        return bool(response.data)

    @staticmethod
    def get_user_id(camera_id: str) -> Optional[str]:
        """Owner of the camera, or ``None`` if the camera does not exist (no exception)."""
        return CameraRepository.get_owner_id(camera_id)

    @staticmethod
    def get_state_of_camera(camera_id: str) -> Optional[dict]:
        """AI feature flags of the camera, or ``None`` if the camera does not exist."""
        response = (
            supabase
            .from_("cameras")
            .select("person_detection_enabled", "face_recognition_enabled")
            .eq("id", camera_id)
            .limit(1)
            .execute()
        )
        rows = response.data or []
        if not rows:
            return None
        row = rows[0]
        return {
            "person_detection_enabled": bool(row.get("person_detection_enabled") or False),
            "face_recognition_enabled": bool(row.get("face_recognition_enabled") or False),
        }

    @staticmethod
    def set_online(camera_id: str, online: bool) -> bool:
        """``cameras.is_online``, written by the server from the camera websocket state (needs the
        service-role key: RLS hides other users' rows). Returns False if no such camera."""
        response = (
            supabase
            .table("cameras")
            .update({"is_online": bool(online)})
            .eq("id", camera_id)
            .execute()
        )
        return bool(response.data)

    # ---- P5-1 ----
    @staticmethod
    def get_ai_descriptions_enabled(camera_id: str) -> bool:
        """``cameras.ai_descriptions_enabled`` (opt-in to sending snapshots to Claude). Raises on a DB
        error and when the column does not exist yet: callers treat both as "not opted in"."""
        rows = (supabase.table("cameras").select("ai_descriptions_enabled")
                .eq("id", camera_id).limit(1).execute().data) or []
        return bool(rows and rows[0].get("ai_descriptions_enabled"))

    @staticmethod
    def list_for_user(user_id: str) -> list:
        """``[{"id", "name"}]`` of the cameras owned by ``user_id``."""
        return (supabase.table("cameras").select("id,name")
                .eq("user_id", user_id).execute().data) or []
