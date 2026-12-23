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
    @staticmethod
    def list_for_cameras(camera_ids: list):
        """``[{"camera_id", "name"}]`` of the zones of these cameras (one query)."""
        if not camera_ids:
            return []
        return (supabase.table("restricted_zones").select("camera_id,name")
                .in_("camera_id", list(camera_ids)).execute().data) or []
