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
    def get_user_id(camera_id: str) -> str:
        response = (
            supabase
            .from_("cameras")
            .select("user_id")
            .eq("id", camera_id)
            .single()
            .execute()
        )

        if not response.data:
            return ""
        
        return response.data.get("user_id", "")
    

    @staticmethod
    def get_state_of_camera(camera_id: str):
        response = (
            supabase
            .from_("cameras")
            .select("person_detection_enabled", "face_recognition_enabled")
            .eq("id", camera_id)
            .single()
            .execute()
        )

        if not response.data:
            return ""
        
        return {
            "person_detection_enabled": response.data.get(
                "person_detection_enabled", False
            ),
            "face_recognition_enabled": response.data.get(
                "face_recognition_enabled", False
            )
        }
