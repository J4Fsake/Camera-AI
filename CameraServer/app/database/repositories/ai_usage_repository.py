from app.database.supabase_client import supabase


class AiUsageRepository:
    """``ai_usage`` table (migration ``20261223170000_p5_1_event_search.sql``): Claude tokens and
    estimated cost per ``(day, user_id, kind)``. Written with the service-role key only."""

    @staticmethod
    def add(day: str, user_id: str, kind: str, calls: int, input_tokens: int, output_tokens: int,
            cost_usd: float) -> None:
        """Atomic increment (RPC ``ai_usage_add``), so several consumers/API workers can share a budget."""
        supabase.rpc("ai_usage_add", {
            "p_day": day, "p_user_id": user_id, "p_kind": kind, "p_calls": int(calls),
            "p_input_tokens": int(input_tokens), "p_output_tokens": int(output_tokens),
            "p_cost_usd": round(float(cost_usd), 6),
        }).execute()

    @staticmethod
    def spent(day: str, user_id: str, kind: str) -> float:
        rows = (supabase.table("ai_usage").select("cost_usd").eq("day", day).eq("user_id", user_id)
                .eq("kind", kind).limit(1).execute().data) or []
        return float(rows[0]["cost_usd"]) if rows else 0.0
