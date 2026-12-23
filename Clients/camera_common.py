"""Shared CLI + connection helpers for the camera simulators.

Every simulator needs the server address, the camera id and the camera's device token (created in
the website: Dashboard -> edit camera -> "Tạo token thiết bị"). Each can come from a flag or an env var:

    --server     CAMERA_SERVER        default ws://127.0.0.1:8000  (use wss:// behind TLS)
    --camera-id  CAMERA_ID
    --token      CAMERA_DEVICE_TOKEN  (prefer the env var: flags show up in the process list)

The token is sent as ``Authorization: Bearer <token>``. The server checks it before accepting the
WebSocket; a wrong token is refused (HTTP 403 during the handshake) and the simulator stops instead
of retrying forever.
"""

import argparse
import inspect
import os
import sys
import uuid

import websockets

import repo_env  # noqa: F401  (CAMERA_* keys from the repo-root .env, before the defaults below are read)

AUTH_FAILED_STATUSES = {401, 403}


def build_parser(description: str, default_camera_id: str = "") -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument(
        "--server",
        default=os.environ.get("CAMERA_SERVER", "ws://127.0.0.1:8000"),
        help="Server base URL, ws://host:port or wss://host (env CAMERA_SERVER)",
    )
    parser.add_argument(
        "--camera-id",
        default=os.environ.get("CAMERA_ID", default_camera_id),
        help="Camera UUID from the website (env CAMERA_ID)",
    )
    parser.add_argument(
        "--token",
        default=os.environ.get("CAMERA_DEVICE_TOKEN", ""),
        help="Device token from the website (env CAMERA_DEVICE_TOKEN)",
    )
    return parser


def validate_args(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    try:
        uuid.UUID(args.camera_id)
    except (ValueError, TypeError):
        parser.error("--camera-id (or CAMERA_ID) must be the camera's UUID")
    if not args.token:
        parser.error("--token (or CAMERA_DEVICE_TOKEN) is required: create one in the website's camera dialog")
    server = args.server.rstrip("/")
    if server.startswith("http://"):
        server = "ws://" + server[len("http://"):]
    elif server.startswith("https://"):
        server = "wss://" + server[len("https://"):]
    if not server.startswith(("ws://", "wss://")):
        parser.error("--server must start with ws://, wss://, http:// or https://")
    args.server = server


def ws_url(args: argparse.Namespace) -> str:
    return f"{args.server}/ws_camera/{args.camera_id}"


def connect(args: argparse.Namespace, **kwargs):
    """``websockets.connect`` with the device token header (``additional_headers`` since websockets 14,
    ``extra_headers`` before)."""
    headers = {"Authorization": f"Bearer {args.token}"}
    params = inspect.signature(websockets.connect).parameters
    key = "additional_headers" if "additional_headers" in params or "extra_headers" not in params else "extra_headers"
    return websockets.connect(ws_url(args), **{key: headers}, **kwargs)


def exit_if_auth_failed(exc: Exception) -> None:
    """Stop on an auth rejection (retrying with the same token cannot succeed)."""
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None) or getattr(exc, "status_code", None)
    if status in AUTH_FAILED_STATUSES:
        print(
            f"Server refused the device token (HTTP {status}). Check --camera-id/--token, "
            "or create a new token in the website.",
            file=sys.stderr,
        )
        sys.exit(2)
