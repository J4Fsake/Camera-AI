from app.database.supabase_client import supabase


class EventRepository:
    """``events`` table (migration ``20261223130000_p1_7_events.sql``). Service-role client: every
    row carries the camera owner's ``user_id``, which RLS uses for the website's reads."""

    @staticmethod
    def insert(row: dict) -> None:
        supabase.table("events").insert(row).execute()

    @staticmethod
    def upsert(row: dict) -> None:
        """Insert unless a row with this ``id`` (= event_id) exists: ``ON CONFLICT (id) DO NOTHING``, so a
        redelivered event never overwrites the ``notify_status`` an earlier delivery wrote (P2-3)."""
        supabase.table("events").upsert(row, on_conflict="id", ignore_duplicates=True, returning="minimal").execute()

    @staticmethod
    def update_notify_status(event_id: str, notify_status: dict) -> None:
        supabase.table("events").update({"notify_status": notify_status}).eq("id", event_id).execute()
