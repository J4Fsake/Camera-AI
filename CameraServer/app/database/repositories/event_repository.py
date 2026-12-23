from app.database.supabase_client import supabase


class EventRepository:
    """``events`` table (migration ``20261223130000_p1_7_events.sql``). Service-role client: every
    row carries the camera owner's ``user_id``, which RLS uses for the website's reads."""

    @staticmethod
    def insert(row: dict) -> None:
        supabase.table("events").insert(row).execute()

    @staticmethod
    def update_notify_status(event_id: str, notify_status: dict) -> None:
        supabase.table("events").update({"notify_status": notify_status}).eq("id", event_id).execute()
