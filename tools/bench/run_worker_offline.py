"""Start the AI worker (``python -m app.worker``, P2-2) with Supabase and notification sending stubbed
out (benchmarks / end-to-end checks only). Same stubs as ``run_server_offline.py``: every UUID camera
exists, is owned by the bench user, has person detection (``--ai``) and face recognition (``--face``)
on, one restricted zone (or ``--zones-file``); ``events`` rows are printed, nothing is sent.

Needs a running MediaMTX (whose auth hook is served by ``run_server_offline.py``, so the internal
credential ``internal`` / ``--mediamtx-internal-password`` is accepted) and Redis:

    python tools/bench/run_worker_offline.py --redis-url redis://127.0.0.1:6379/0 \\
        --mediamtx-api http://127.0.0.1:9997 --mediamtx-rtsp rtsp://127.0.0.1:8554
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

from bench_common import DEFAULT_DEVICE_TOKEN, DEFAULT_JWT_SECRET, DEFAULT_MEDIAMTX_INTERNAL_PASSWORD  # noqa: E402
from offline_stubs import install_stubs, offline_env  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--redis-url", default="redis://127.0.0.1:6379/0")
    ap.add_argument("--mediamtx-api", default="http://127.0.0.1:9997")
    ap.add_argument("--mediamtx-rtsp", default="rtsp://127.0.0.1:8554")
    ap.add_argument("--mediamtx-internal-password", default=DEFAULT_MEDIAMTX_INTERNAL_PASSWORD)
    ap.add_argument("--ai", choices=["on", "off"], default="on", help="person detection flag of every camera")
    ap.add_argument("--face", choices=["on", "off"], default=None, help="face recognition (default: same as --ai)")
    ap.add_argument("--gallery", default=None, help="dir with known_faces/ + known_face_embeddings/")
    ap.add_argument("--no-zone", action="store_true")
    ap.add_argument("--zones-file", default=None, help="JSON list of zone rows, re-read on every lookup")
    ap.add_argument("--metrics-port", type=int, default=9100)
    ap.add_argument("--frame-skip", type=int, default=None, help="WORKER_FRAME_SKIP (default: setting, 1)")
    ap.add_argument("--log-level", default="INFO")
    ap.add_argument("--data-dir", default=None, help="snapshots go here (share it with the offline server)")
    args = ap.parse_args()

    data_dir = Path(args.data_dir) if args.data_dir else Path(tempfile.mkdtemp(prefix="camera-worker-"))
    data_dir.mkdir(parents=True, exist_ok=True)
    if args.gallery:
        for sub in ("known_faces", "known_face_embeddings"):
            if (Path(args.gallery) / sub).is_dir():
                shutil.copytree(Path(args.gallery) / sub, data_dir / sub, dirs_exist_ok=True)

    os.environ.update(offline_env(
        data_dir, jwt_secret=DEFAULT_JWT_SECRET, log_level=args.log_level, pipeline_mode="media_server",
        hook_secret="", internal_password=args.mediamtx_internal_password))
    os.environ.update({
        "REDIS_URL": args.redis_url, "MEDIAMTX_API_URL": args.mediamtx_api, "MEDIAMTX_RTSP_URL": args.mediamtx_rtsp,
        "WORKER_METRICS_PORT": str(args.metrics_port), "WORKER_METRICS_HOST": "0.0.0.0",
    })
    if args.frame_skip:
        os.environ["WORKER_FRAME_SKIP"] = str(args.frame_skip)
    os.chdir(SERVER_DIR)
    sys.path.insert(0, str(SERVER_DIR))

    ai = args.ai == "on"
    face = ai if args.face is None else args.face == "on"
    install_stubs(device_token=DEFAULT_DEVICE_TOKEN, ai=ai, face=face, no_zone=args.no_zone,
                  zones_file=args.zones_file, tag="offline-worker")

    from app.worker.main import main as worker_main

    print(f"[offline-worker] ai={args.ai} face={face} redis={args.redis_url} data={data_dir}", flush=True)
    try:
        return worker_main()
    finally:
        if not args.data_dir:
            shutil.rmtree(data_dir, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
