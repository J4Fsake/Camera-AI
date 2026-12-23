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
import os
import shutil
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SERVER_DIR = REPO / "CameraServer"
sys.path.insert(0, str(Path(__file__).resolve().parent))

from bench_common import (  # noqa: E402
    DEFAULT_DEVICE_TOKEN,
    DEFAULT_JWT_SECRET,
    DEFAULT_MEDIAMTX_INTERNAL_PASSWORD,
)
from offline_stubs import install_stubs, offline_env  # noqa: E402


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
    ap.add_argument("--zones-file", default=None,
                    help="JSON list of zone rows, re-read on every lookup (overrides the default zone)")
    ap.add_argument("--redis-url", default=None, help="REDIS_URL: publish control messages to the AI worker")
    ap.add_argument("--data-dir", default=None, help="recordings / snapshots go here (default: temp dir)")
    ap.add_argument("--event-log", default=None,
                    help="JSON-lines file: one line per stored event and per stub send (event_latency.py)")
    args = ap.parse_args()

    data_dir = Path(args.data_dir) if args.data_dir else Path(tempfile.mkdtemp(prefix="camera-bench-"))
    data_dir.mkdir(parents=True, exist_ok=True)
    if args.gallery:
        for sub in ("known_faces", "known_face_embeddings"):
            if (Path(args.gallery) / sub).is_dir():
                shutil.copytree(Path(args.gallery) / sub, data_dir / sub, dirs_exist_ok=True)

    # ---- environment: dummy Supabase, no senders, scratch storage ----
    os.environ.update(offline_env(
        data_dir, jwt_secret=args.jwt_secret, log_level=args.log_level, pipeline_mode=args.pipeline_mode,
        hook_secret=args.mediamtx_hook_secret, internal_password=args.mediamtx_internal_password))
    os.environ["REDIS_URL"] = args.redis_url or ""   # never a Redis from a real .env
    os.chdir(SERVER_DIR)
    sys.path.insert(0, str(SERVER_DIR))

    ai = args.ai == "on"
    face = ai if args.face is None else args.face == "on"
    install_stubs(device_token=args.device_token, ai=ai, face=face, no_zone=args.no_zone,
                  zones_file=args.zones_file, event_log=args.event_log)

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
