import logging

from supabase import create_client

from app.core.config import settings

logger = logging.getLogger(__name__)

if not settings.supabase_service_role_key:
    # RLS filters by auth.uid(), so with the anon key the server sees no rows (SEC-6).
    logger.warning(
        "SUPABASE_SERVICE_ROLE_KEY is not set: falling back to the anon key; "
        "camera/zone/notification lookups will fail under RLS"
    )

# Server-side client. Uses the service-role key, which bypasses RLS: every query must filter by the
# camera/user it is acting for (routes check ownership first, see app/core/auth.py).
supabase = create_client(settings.supabase_url, settings.backend_supabase_key)
