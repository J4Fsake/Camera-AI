from app.database.supabase_client import supabase


class UserRoleRepository:
    @staticmethod
    def is_admin(user_id: str) -> bool:
        response = (
            supabase
            .table("user_roles")
            .select("role")
            .eq("user_id", user_id)
            .eq("role", "admin")
            .limit(1)
            .execute()
        )
        return bool(response.data)
