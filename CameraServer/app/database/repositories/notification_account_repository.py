from app.database.supabase_client import supabase


class NotificationAccountRepository:
    @staticmethod
    def get_by_user_id(user_id: str):
        accounts = (
            supabase
            .from_("notification_accounts")
            .select("type, value")
            .eq("user_id", user_id)
            .execute()
        )

        return accounts.data or []
