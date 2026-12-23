"""Tiny stdlib HTTP server of the worker: ``/metrics`` (Prometheus, ``METRICS_TOKEN`` honoured like the
API) and ``/healthz`` (liveness: 503 when the main loop stopped ticking). No web framework."""

import json
import logging
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable, Optional

from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

logger = logging.getLogger(__name__)


def make_handler(health: Callable[[], tuple], metrics_token: Optional[str]):
    class Handler(BaseHTTPRequestHandler):
        server_version = "camera-ai-worker"

        def do_GET(self):  # noqa: N802 (stdlib name)
            path = self.path.split("?", 1)[0]
            if path == "/healthz":
                ok, body = health()
                self._send(200 if ok else 503, "application/json", json.dumps(body).encode())
            elif path == "/metrics":
                if metrics_token:
                    auth = self.headers.get("Authorization", "")
                    supplied = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
                    if not secrets.compare_digest(supplied.encode(), metrics_token.encode()):
                        self._send(401, "text/plain", b"invalid metrics token")
                        return
                self._send(200, CONTENT_TYPE_LATEST, generate_latest())
            else:
                self._send(404, "text/plain", b"not found")

        def _send(self, status: int, ctype: str, body: bytes):
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt, *args):  # quiet: Prometheus scrapes every 5 s
            pass

    return Handler


class HealthServer:
    def __init__(self, host: str, port: int, health: Callable[[], tuple], metrics_token: Optional[str] = None):
        self._server = ThreadingHTTPServer((host, port), make_handler(health, metrics_token))
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, name="worker-http", daemon=True)

    @property
    def port(self) -> int:
        return self._server.server_address[1]

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
