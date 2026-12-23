"""Supabase / notification stubs shared by run_server_offline.py and run_worker_offline.py.

Nothing in ``CameraServer/app`` is changed: call ``offline_env`` + ``os.environ.update`` and
``install_stubs`` BEFORE importing ``app.main`` / ``app.worker.main``. Every credential-bearing setting is
overridden, so a real ``CameraServer/.env`` is never used to talk to Supabase, Gmail or Telegram.
"""

import hashlib
import json
import sys
import threading
import time
import types
from pathlib import Path

from bench_common import (
    BENCH_USER_ID,
    DEFAULT_MEDIAMTX_INTERNAL_USER,
    OFFLINE_SUPABASE_URL,
)

# Central band (normalised 0-1) down to the bottom edge: people in the middle trigger intrusion events
# with either anchor (the default "foot" point of someone cut off by the frame edge is at y = 1.0).
ZONE = {"id": "bench-zone", "name": "bench",
        "polygon_points": [[0.25, 0.05], [0.75, 0.05], [0.75, 1.01], [0.25, 1.01]]}


def offline_env(data_dir: Path, *, jwt_secret: str, log_level: str, pipeline_mode: str,
                hook_secret: str, internal_password: str) -> dict:
    return {
        "SUPABASE_URL": OFFLINE_SUPABASE_URL, "SUPABASE_KEY": "offline",
        "VITE_SUPABASE_URL": OFFLINE_SUPABASE_URL, "VITE_SUPABASE_PUBLISHABLE_KEY": "offline",
        "SUPABASE_SERVICE_ROLE_KEY": "", "SUPABASE_JWT_SECRET": jwt_secret,
        "SUPABASE_JWT_ISSUER": "", "SUPABASE_JWKS_URL": "", "STREAM_TOKEN_SECRET": "",
        "GMAIL_USER": "", "GMAIL_APP_PASSWORD": "", "TELEGRAM_BOT_TOKEN": "",
        "gmail": "", "app_password": "", "telegram_bot_token": "",
        "METRICS_TOKEN": "", "LOG_LEVEL": log_level.upper(),
        "PIPELINE_MODE": pipeline_mode, "MEDIAMTX_HOOK_SECRET": hook_secret,
        "MEDIAMTX_INTERNAL_USER": DEFAULT_MEDIAMTX_INTERNAL_USER,
        "MEDIAMTX_INTERNAL_PASSWORD": internal_password,
        "RECORDINGS_PATH": str(data_dir / "recordings"),
        "SAVED_IMAGES_PATH": str(data_dir / "saved_images"),
        "KNOWN_FACES_PATH": str(data_dir / "known_faces"),
        "KNOWN_FACE_EMBEDDINGS_PATH": str(data_dir / "known_face_embeddings"),
    }


def install_stubs(*, device_token: str, ai: bool, face: bool, no_zone: bool = False,
                  zones_file: str | None = None, tag: str = "offline-server",
                  event_log: str | None = None) -> dict:
    """Fake ``app.database.supabase_client`` + patched repositories / senders. Returns the dict that
    collects ``events`` rows. ``zones_file`` (JSON list of zone rows) is re-read on every lookup, so a
    test can change the zones and call ``POST /update_zone``.

    ``event_log`` (P4-3): JSON-lines file, one line per stored event (``kind: event``, with the row's
    ``started_at`` / ``detected_at``) and one per stub send (``kind: send``, ``ts`` = the instant the
    "provider" accepted the message), for ``event_latency.py`` (legacy in-process delivery)."""

    class _NoSupabase:
        def __getattr__(self, name):
            raise RuntimeError("Supabase is stubbed out in the offline benchmark server")

    fake = types.ModuleType("app.database.supabase_client")
    fake.supabase = _NoSupabase()
    sys.modules["app.database.supabase_client"] = fake

    from app.database.repositories.camera_repository import CameraRepository
    from app.database.repositories.event_repository import EventRepository
    from app.database.repositories.notification_account_repository import NotificationAccountRepository
    from app.database.repositories.restricted_zone_repository import RestrictedZoneRepository
    from app.database.repositories.user_role_repository import UserRoleRepository
    from app.utils.notification import GmailSender, TelegramSender

    device_hash = hashlib.sha256(device_token.encode()).hexdigest()

    def zones(camera_id):
        if zones_file:
            return json.loads(Path(zones_file).read_text(encoding="utf-8"))
        return [] if no_zone else [dict(ZONE)]

    CameraRepository.get_owner_id = staticmethod(lambda camera_id: BENCH_USER_ID)
    CameraRepository.get_device_token_hash = staticmethod(lambda camera_id: device_hash)
    CameraRepository.set_device_token_hash = staticmethod(lambda camera_id, token_hash: True)
    UserRoleRepository.is_admin = staticmethod(lambda user_id: False)
    CameraRepository.get_user_id = staticmethod(lambda camera_id: BENCH_USER_ID)
    CameraRepository.set_online = staticmethod(lambda camera_id, online: True)  # P1-2 is_online sync
    CameraRepository.get_state_of_camera = staticmethod(
        lambda camera_id: {"person_detection_enabled": ai, "face_recognition_enabled": ai and face})
    RestrictedZoneRepository.get_by_camera_id = staticmethod(zones)
    # Never send anything: succeed instantly so notifications_total{status="ok"} still moves.
    log_lock = threading.Lock()

    def _log(**fields):
        if event_log:
            with log_lock, open(event_log, "a", encoding="utf-8") as f:
                f.write(json.dumps({**fields, "ts": round(time.time(), 3)}) + "\n")

    def _stub_send(channel):
        def send(self, recipient, subject, body, image_path=None):
            from app.core.logging import event_id_var

            _log(kind="send", channel=channel, recipient=recipient, event_id=event_id_var.get())
        return send

    for channel, sender in (("gmail", GmailSender), ("telegram", TelegramSender)):
        sender.configured = property(lambda self: True)
        sender.send = _stub_send(channel)
    NotificationAccountRepository.get_by_user_id = staticmethod(
        lambda user_id: [{"type": "gmail", "value": "bench@example.invalid"},
                         {"type": "telegram", "value": "100000001"}])

    events = {}

    def _insert(row):
        events[row["id"]] = row
        _log(kind="event", id=row["id"], camera_id=row.get("camera_id"), started_at=row.get("started_at"),
             detected_at=row.get("detected_at"))
        print(f"[{tag}] event {row['id'][:8]} zones={row['zone_names']} "
              f"identity={row['identity_name']} track={row['track_id']} snapshot={row['snapshot_path']}", flush=True)

    def _update(event_id, status):
        print(f"[{tag}] event {event_id[:8]} notify_status="
              f"{ {c: s['status'] for c, s in status.items()} }", flush=True)

    EventRepository.insert = staticmethod(_insert)
    EventRepository.update_notify_status = staticmethod(_update)
    return events
