from app.database.supabase_client import supabase

class CameraRepository:
    @staticmethod
    def get_camera_by_id(camera_id: str):
        return (
            supabase
            .table("cameras")
            .select("id, password")
            .eq("id", camera_id)
            .single()
            .execute()
        )
    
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
