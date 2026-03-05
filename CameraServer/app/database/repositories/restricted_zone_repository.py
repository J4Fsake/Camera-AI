from app.database.supabase_client import supabase

class RestrictedZoneRepository:
    @staticmethod
    def get_by_camera_id(camera_id: str):
        response = (
            supabase
            .table("restricted_zones")
            .select("id, name, polygon_points")
            .eq("camera_id", camera_id)
            .execute()
        )

        if not response.data:
            return []

        return response.data