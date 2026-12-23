from app.database.supabase_client import supabase


class NotificationLogRepository:
    """``notification_log`` table (migration ``20261223160000_p2_3_notification_log.sql``): one row per
    ``(event_id, channel, recipient)`` (unique), written by the event consumer right after each
    delivery attempt. A row with ``status = 'sent'`` means "never send this alert to this recipient
    again", which makes redelivered ``events`` stream entries idempotent."""

    @staticmethod
    def sent(event_id: str) -> set:
        """``{(channel, recipient)}`` that already received the alert of ``event_id``."""
        rows = (supabase.table("notification_log").select("channel,recipient")
                .eq("event_id", event_id).eq("status", "sent").execute().data) or []
        return {(str(r["channel"]), str(r["recipient"])) for r in rows}

    @staticmethod
    def record(row: dict) -> None:
        """Upsert on ``(event_id, channel, recipient)``: the latest status / attempts / error win."""
        (supabase.table("notification_log")
         .upsert(row, on_conflict="event_id,channel,recipient", returning="minimal").execute())
