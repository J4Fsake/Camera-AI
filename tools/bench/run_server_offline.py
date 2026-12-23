"""Start CameraServer with Supabase and notification sending stubbed out (benchmarks only).

Nothing in ``CameraServer/app`` is changed: before importing the app this script
  * puts a fake ``app.database.supabase_client`` in ``sys.modules`` (any real call raises),
  * monkeypatches the repositories (camera owner, device token, feature flags, zones, roles,
    notification accounts),
  * monkeypatches the Gmail/Telegram senders to no-ops that report success, and keeps ``events``
    rows in memory (each row and its notify_status is printed),
  * overrides every credential-bearing setting via environment variables, so a real
    ``CameraServer/.env`` is never used to talk to Supabase, Gmail or Telegram.

Auth (P0-4) stays on, with bench credentials: every UUID camera exists, is owned by
``bench_common.BENCH_USER_ID`` and accepts the device token ``--device-token`` (default
"bench-device-token"); user JWTs are HS256-signed with ``--jwt-secret`` (sim_viewers.py mints them).
The MediaMTX auth hook (P2-1) accepts the internal credential ``internal`` /
``--mediamtx-internal-password`` and, with ``--mediamtx-hook-secret``, requires that hook secret.

    python tools/bench/run_server_offline.py --ai on --port 8000
"""

import argparse
import hashlib
import os
import shutil
import sys
import tempfile
import types
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SERVER_DIR = REPO / "CameraServer"
sys.path.insert(0, str(Path(__file__).resolve().parent))

from bench_common import (  # noqa: E402
    BENCH_USER_ID,
    DEFAULT_DEVICE_TOKEN,
    DEFAULT_JWT_SECRET,
    DEFAULT_MEDIAMTX_INTERNAL_PASSWORD,
    DEFAULT_MEDIAMTX_INTERNAL_USER,
    OFFLINE_SUPABASE_URL,
)

# Central band (normalised 0-1) down to the bottom edge: people in the middle trigger intrusion events
# with either anchor (the default "foot" point of someone cut off by the frame edge is at y = 1.0).
ZONE = {"id": "bench-zone", "name": "bench",
        "polygon_points": [[0.25, 0.05], [0.75, 0.05], [0.75, 1.01], [0.25, 1.01]]}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--ai", choices=["on", "off"], default="off",
                    help="person detection + face recognition flags for every camera")
    ap.add_argument("--face", choices=["on", "off"], default=None,
                    help="override the face recognition flag (default: same as --ai)")
    ap.add_argument("--gallery", default=None,
                    help="dir with known_faces/ and known_face_embeddings/ copied into the data dir")
    ap.add_argument("--device-token", default=DEFAULT_DEVICE_TOKEN, help="device token accepted for every camera")
    ap.add_argument("--jwt-secret", default=DEFAULT_JWT_SECRET, help="HS256 secret for user JWTs (bench only)")
    ap.add_argument("--pipeline-mode", choices=["legacy_ws", "media_server"], default="legacy_ws",
                    help="media_server: no API SegmentWriter (MediaMTX records)")
    ap.add_argument("--mediamtx-hook-secret", default="", help="secret MediaMTX must send to the auth hook")
    ap.add_argument("--mediamtx-internal-password", default=DEFAULT_MEDIAMTX_INTERNAL_PASSWORD,
                    help="password of the MediaMTX internal credential (bench only)")
    ap.add_argument("--log-level", default="WARNING",
                    help="server log level (INFO shows recorder / model-load lines)")
    ap.add_argument("--no-zone", action="store_true", help="do not define a restricted zone")
    ap.add_argument("--data-dir", default=None, help="recordings / snapshots go here (default: temp dir)")
    args = ap.parse_args()

    data_dir = Path(args.data_dir) if args.data_dir else Path(tempfile.mkdtemp(prefix="camera-bench-"))
    data_dir.mkdir(parents=True, exist_ok=True)
    if args.gallery:
        for sub in ("known_faces", "known_face_embeddings"):
            if (Path(args.gallery) / sub).is_dir():
                shutil.copytree(Path(args.gallery) / sub, data_dir / sub, dirs_exist_ok=True)

    # ---- environment: dummy Supabase, no senders, scratch storage ----
    env = {
        "SUPABASE_URL": OFFLINE_SUPABASE_URL, "SUPABASE_KEY": "offline",
        "VITE_SUPABASE_URL": OFFLINE_SUPABASE_URL, "VITE_SUPABASE_PUBLISHABLE_KEY": "offline",
        "SUPABASE_SERVICE_ROLE_KEY": "", "SUPABASE_JWT_SECRET": args.jwt_secret,
        "SUPABASE_JWT_ISSUER": "", "SUPABASE_JWKS_URL": "", "STREAM_TOKEN_SECRET": "",
        "GMAIL_USER": "", "GMAIL_APP_PASSWORD": "", "TELEGRAM_BOT_TOKEN": "",
        "gmail": "", "app_password": "", "telegram_bot_token": "",
        "METRICS_TOKEN": "", "LOG_LEVEL": args.log_level.upper(),
        "PIPELINE_MODE": args.pipeline_mode, "MEDIAMTX_HOOK_SECRET": args.mediamtx_hook_secret,
        "MEDIAMTX_INTERNAL_USER": DEFAULT_MEDIAMTX_INTERNAL_USER,
        "MEDIAMTX_INTERNAL_PASSWORD": args.mediamtx_internal_password,
        "RECORDINGS_PATH": str(data_dir / "recordings"),
        "SAVED_IMAGES_PATH": str(data_dir / "saved_images"),
        "KNOWN_FACES_PATH": str(data_dir / "known_faces"),
        "KNOWN_FACE_EMBEDDINGS_PATH": str(data_dir / "known_face_embeddings"),
    }
    os.environ.update(env)
    os.chdir(SERVER_DIR)
    sys.path.insert(0, str(SERVER_DIR))

    # ---- fake Supabase client ----
    class _NoSupabase:
        def __getattr__(self, name):
            raise RuntimeError("Supabase is stubbed out in the offline benchmark server")

    fake = types.ModuleType("app.database.supabase_client")
    fake.supabase = _NoSupabase()
    sys.modules["app.database.supabase_client"] = fake

    from app.database.repositories.camera_repository import CameraRepository
    from app.database.repositories.notification_account_repository import NotificationAccountRepository
    from app.database.repositories.restricted_zone_repository import RestrictedZoneRepository
    from app.database.repositories.user_role_repository import UserRoleRepository
    from app.database.repositories.event_repository import EventRepository
    from app.utils.notification import GmailSender, TelegramSender

    device_hash = hashlib.sha256(args.device_token.encode()).hexdigest()
    ai = args.ai == "on"
    face = ai if args.face is None else args.face == "on"

    CameraRepository.get_owner_id = staticmethod(lambda camera_id: BENCH_USER_ID)
    CameraRepository.get_device_token_hash = staticmethod(lambda camera_id: device_hash)
    CameraRepository.set_device_token_hash = staticmethod(lambda camera_id, token_hash: True)
    UserRoleRepository.is_admin = staticmethod(lambda user_id: False)
    CameraRepository.get_user_id = staticmethod(lambda camera_id: BENCH_USER_ID)
    CameraRepository.set_online = staticmethod(lambda camera_id, online: True)  # P1-2 is_online sync
    CameraRepository.get_state_of_camera = staticmethod(
        lambda camera_id: {"person_detection_enabled": ai, "face_recognition_enabled": ai and face})
    RestrictedZoneRepository.get_by_camera_id = staticmethod(
        lambda camera_id: [] if args.no_zone else [dict(ZONE)])
    # Never send anything: succeed instantly so notifications_total{status="ok"} still moves.
    for sender in (GmailSender, TelegramSender):
        sender.configured = property(lambda self: True)
        sender.send = lambda self, *a, **k: None
    NotificationAccountRepository.get_by_user_id = staticmethod(
        lambda user_id: [{"type": "gmail", "value": "bench@example.invalid"},
                         {"type": "telegram", "value": "100000001"}])

    events = {}

    def _insert(row):
        events[row["id"]] = row
        print(f"[offline-server] event {row['id'][:8]} zones={row['zone_names']} "
              f"identity={row['identity_name']} track={row['track_id']} snapshot={row['snapshot_path']}", flush=True)

    def _update(event_id, status):
        print(f"[offline-server] event {event_id[:8]} notify_status="
              f"{ {c: s['status'] for c, s in status.items()} }", flush=True)

    EventRepository.insert = staticmethod(_insert)
    EventRepository.update_notify_status = staticmethod(_update)

    import uvicorn
    import app.main  # noqa: F401  (builds the singletons after the stubs are in place)

    print(f"[offline-server] ai={args.ai} face={face} pipeline={args.pipeline_mode} "
          f"device_token={args.device_token!r} data={data_dir}", flush=True)
    try:
        uvicorn.run(app.main.app, host=args.host, port=args.port, log_level="warning")
    finally:
        if not args.data_dir:
            shutil.rmtree(data_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
