"""Readiness checks for ``GET /readyz`` (liveness is the trivial ``/healthz`` in ``app.main``)."""

import logging
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout

from app.core.config import settings

logger = logging.getLogger(__name__)

_SUPABASE_TIMEOUT_S = 3.0
_CACHE_TTL_S = 5.0

_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="readyz")
_cache: dict = {"at": 0.0, "value": None}


def _ping_supabase() -> None:
    from app.database.supabase_client import supabase

    supabase.table("cameras").select("id").limit(1).execute()


def check_supabase() -> dict:
    """Cheap one-row query, 3 s timeout, cached 5 s so probes can't hammer Supabase."""
    now = time.monotonic()
    if _cache["value"] is not None and now - _cache["at"] < _CACHE_TTL_S:
        return _cache["value"]
    try:
        _pool.submit(_ping_supabase).result(timeout=_SUPABASE_TIMEOUT_S)
        result = {"ok": True}
    except FutureTimeout:
        result = {"ok": False, "error": "timeout"}
    except Exception as exc:  # noqa: BLE001 - report any failure as "not ready"
        logger.warning("readyz: supabase check failed: %s", type(exc).__name__)
        result = {"ok": False, "error": type(exc).__name__}
    _cache.update(at=now, value=result)
    return result


def check_model_file() -> dict:
    return {"ok": settings.yolo_model_path.is_file()}


def readiness(camera_manager, control_bus=None) -> tuple[bool, dict]:
    """Returns (ready, details). Models load lazily per camera, so ``recorders`` is informational.
    With ``REDIS_URL`` set, Redis must answer PING (control messages to the AI worker)."""
    checks = {"supabase": check_supabase(), "yolo_model_file": check_model_file()}
    if control_bus is not None and getattr(control_bus, "enabled", False):
        checks["redis"] = {"ok": control_bus.ping()}
    ids = camera_manager.all_camera_ids() if camera_manager is not None else []
    checks["recorders"] = {"ok": True, "count": len(ids)}
    return all(c["ok"] for c in checks.values()), checks
