from typing import Optional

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

    # ---- P5-1: AI descriptions and natural-language search ----
    @staticmethod
    def get_ai_state(event_id: str) -> Optional[dict]:
        """``{"camera_id", "user_id", "has_description"}`` or ``None`` if there is no such row."""
        rows = (supabase.table("events").select("camera_id,user_id,ai_description")
                .eq("id", event_id).limit(1).execute().data) or []
        if not rows:
            return None
        row = rows[0]
        return {"camera_id": row["camera_id"], "user_id": row["user_id"],
                "has_description": row.get("ai_description") is not None}

    @staticmethod
    def set_ai_description(event_id: str, description: dict) -> bool:
        """Store the description unless one is already there (a redelivered event is not paid for twice)."""
        rows = (supabase.table("events").update({"ai_description": description})
                .eq("id", event_id).is_("ai_description", "null").execute().data) or []
        return bool(rows)

    @staticmethod
    def search(*, user_id: str, camera_ids: list, time_from: Optional[str], time_to: Optional[str],
               tz: str, tod_from: Optional[str], tod_to: Optional[str], zone_names: list,
               identity: Optional[str], text_terms: list, limit: int) -> list:
        """RPC ``search_events`` (migration ``20261223170000_p5_1_event_search.sql``). Always scoped to
        ``user_id`` AND ``camera_ids`` inside the function (the service-role client bypasses RLS)."""
        params = {
            "p_user_id": user_id, "p_camera_ids": camera_ids, "p_time_from": time_from, "p_time_to": time_to,
            "p_tz": tz, "p_tod_from": tod_from, "p_tod_to": tod_to, "p_zone_names": zone_names,
            "p_identity": identity, "p_text_terms": text_terms, "p_limit": limit,
        }
        return supabase.rpc("search_events", params).execute().data or []
