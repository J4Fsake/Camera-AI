"""Start CameraServer with Supabase and notification sending stubbed out (benchmarks only).

Nothing in ``CameraServer/app`` is changed: before importing the app this script
  * puts a fake ``app.database.supabase_client`` in ``sys.modules`` (any real call raises),
  * monkeypatches the repositories (camera password, feature flags, zones, notification accounts),
  * monkeypatches ``Notification.send_email_image/send_telegram_image`` to no-ops,
  * overrides every credential-bearing setting via environment variables, so a real
    ``CameraServer/.env`` is never used to talk to Supabase, Gmail or Telegram.

Any camera id is accepted; its stream password is ``--password`` (default "bench").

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

# Central rectangle (normalised 0-1): people walking through the middle trigger intrusion events.
ZONE = {"id": "bench-zone", "name": "bench",
        "polygon_points": [[0.25, 0.05], [0.75, 0.05], [0.75, 0.95], [0.25, 0.95]]}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--ai", choices=["on", "off"], default="off",
                    help="person detection + face recognition flags for every camera")
    ap.add_argument("--password", default="bench", help="stream password accepted for every camera")
    ap.add_argument("--no-zone", action="store_true", help="do not define a restricted zone")
    ap.add_argument("--data-dir", default=None, help="recordings / snapshots go here (default: temp dir)")
    args = ap.parse_args()

    data_dir = Path(args.data_dir) if args.data_dir else Path(tempfile.mkdtemp(prefix="camera-bench-"))
    data_dir.mkdir(parents=True, exist_ok=True)

    # ---- environment: dummy Supabase, no senders, scratch storage ----
    env = {
        "SUPABASE_URL": "http://offline.invalid", "SUPABASE_KEY": "offline",
        "VITE_SUPABASE_URL": "http://offline.invalid", "VITE_SUPABASE_PUBLISHABLE_KEY": "offline",
        "GMAIL_USER": "", "GMAIL_APP_PASSWORD": "", "TELEGRAM_BOT_TOKEN": "",
        "gmail": "", "app_password": "", "telegram_bot_token": "",
        "METRICS_TOKEN": "", "LOG_LEVEL": "WARNING",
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
    from app.utils.notification import Notification

    pw_hash = hashlib.sha256(args.password.encode()).hexdigest()
    ai = args.ai == "on"

    CameraRepository.get_camera_by_id = staticmethod(
        lambda camera_id: types.SimpleNamespace(data={"id": camera_id, "password": pw_hash}))
    CameraRepository.get_user_id = staticmethod(lambda camera_id: "bench-user")
    CameraRepository.get_state_of_camera = staticmethod(
        lambda camera_id: {"person_detection_enabled": ai, "face_recognition_enabled": ai})
    NotificationAccountRepository.get_by_user_id = staticmethod(
        lambda user_id: [{"type": "gmail", "value": "bench@example.invalid"}])
    RestrictedZoneRepository.get_by_camera_id = staticmethod(
        lambda camera_id: [] if args.no_zone else [dict(ZONE)])
    # Never send anything: succeed instantly so notifications_total{status="ok"} still moves.
    Notification.send_email_image = lambda self, *a, **k: None
    Notification.send_telegram_image = lambda self, *a, **k: None

    import uvicorn
    import app.main  # noqa: F401  (builds the singletons after the stubs are in place)

    print(f"[offline-server] ai={args.ai} password={args.password!r} data={data_dir}", flush=True)
    try:
        uvicorn.run(app.main.app, host=args.host, port=args.port, log_level="warning")
    finally:
        if not args.data_dir:
            shutil.rmtree(data_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
