"""``public.recordings``: one row per mp4 segment (P1-6).

The server writes with the service-role key (insert when a segment opens, update when it closes);
the website may read its own rows (RLS by ``user_id``). ``path`` is relative to the camera's
recordings folder: ``<YYYY-MM-DD>/record_HHMMSS.mp4``, the same string ``/play_video`` takes.

Until the migration is applied every call raises; callers (``RecordingStore``, the video routes)
treat the table as optional and fall back to ``meta.json``.
"""

from typing import Optional

from app.database.supabase_client import supabase

TABLE = "recordings"


class RecordingRepository:
    @staticmethod
    def insert(row: dict) -> None:
        supabase.table(TABLE).insert(row).execute()

    @staticmethod
    def update(recording_id: str, fields: dict) -> None:
        supabase.table(TABLE).update(fields).eq("id", recording_id).execute()

    @staticmethod
    def list_day(camera_id: str, day: str) -> list[dict]:
        """Rows of one camera whose file is in folder ``day`` (``YYYY-MM-DD``), oldest first."""
        response = (
            supabase
            .table(TABLE)
            .select("id, started_at, ended_at, duration_ms, path, size_bytes, codec")
            .eq("camera_id", camera_id)
            .like("path", f"{day}/%")
            .order("started_at")
            .limit(5000)
            .execute()
        )
        return response.data or []

    @staticmethod
    def delete_day(camera_id: str, day: str) -> Optional[int]:
        response = (
            supabase
            .table(TABLE)
            .delete()
            .eq("camera_id", camera_id)
            .like("path", f"{day}/%")
            .execute()
        )
        return len(response.data or [])
