"""Start the event consumer (``python -m app.event_consumer``, P2-3) with Supabase and the notification
senders stubbed out (end-to-end checks only; nothing is ever sent).

* ``events`` / ``notification_log`` live in a SQLite file (``--db``) with the same idempotency keys as
  the Supabase migrations (``events.id`` primary key, ``UNIQUE (event_id, channel, recipient)``), so
  the "database" survives a killed consumer like the real one does.
* Every stub send is appended to ``<--sends stem>-<pid>.jsonl`` as a JSON line ``{"event_id", "channel", "recipient",
  "ts", "pid"}``: count them per event to prove "no lost event, no duplicate notification".
* ``--fail-telegram``: the Telegram stub always fails like a revoked bot token (HTTP 401), to watch an
  entry go to ``events:dlq`` after ``EVENT_CONSUMER_MAX_DELIVERIES`` while Gmail is sent once.
* ``--no-log-table``: behave as if the notification_log migration were not applied.

    python tools/bench/run_consumer_offline.py --redis-url redis://127.0.0.1:6390/0 \\
        --db %TEMP%/consumer.sqlite --sends %TEMP%/sends.jsonl --min-idle-ms 2000 --max-deliveries 3
"""

import argparse
import json
import os
import sqlite3
import sys
import tempfile
import threading
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
# CAMERA_SERVER_DIR: inside the camera-ai-api image the server code is /app (bench dir mounted elsewhere).
SERVER_DIR = Path(os.environ.get("CAMERA_SERVER_DIR") or REPO / "CameraServer")
sys.path.insert(0, str(Path(__file__).resolve().parent))

from bench_common import DEFAULT_DEVICE_TOKEN, DEFAULT_JWT_SECRET, DEFAULT_MEDIAMTX_INTERNAL_PASSWORD  # noqa: E402
from offline_stubs import install_stubs, offline_env  # noqa: E402


class MissingTable(Exception):
    code = "PGRST205"


class SqliteDb:
    def __init__(self, path: str, *, log_table: bool = True):
        self.path = path
        self.log_table = log_table
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None, timeout=10)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("CREATE TABLE IF NOT EXISTS events (id TEXT PRIMARY KEY, camera_id TEXT, user_id TEXT,"
                           " row TEXT, notify_status TEXT, created_at REAL)")
        self._conn.execute("CREATE TABLE IF NOT EXISTS notification_log (event_id TEXT, channel TEXT,"
                           " recipient TEXT, status TEXT, attempts INTEGER, error TEXT, updated_at REAL,"
                           " UNIQUE (event_id, channel, recipient))")

    def upsert_event(self, row):
        with self._lock:
            self._conn.execute("INSERT INTO events (id, camera_id, user_id, row, notify_status, created_at) "
                               "VALUES (?, ?, ?, ?, '{}', ?) ON CONFLICT (id) DO NOTHING",
                               (row["id"], row["camera_id"], row["user_id"], json.dumps(row), time.time()))

    def update_notify_status(self, event_id, status):
        with self._lock:
            self._conn.execute("UPDATE events SET notify_status = ? WHERE id = ?", (json.dumps(status), event_id))

    def sent(self, event_id):
        if not self.log_table:
            raise MissingTable("Could not find the table 'public.notification_log' in the schema cache")
        with self._lock:
            rows = self._conn.execute("SELECT channel, recipient FROM notification_log WHERE event_id = ? AND "
                                      "status = 'sent'", (event_id,)).fetchall()
        return {(c, r) for c, r in rows}

    def record(self, row):
        if not self.log_table:
            raise MissingTable("Could not find the table 'public.notification_log' in the schema cache")
        with self._lock:
            self._conn.execute(
                "INSERT INTO notification_log (event_id, channel, recipient, status, attempts, error, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT (event_id, channel, recipient) DO UPDATE SET "
                "status = excluded.status, attempts = excluded.attempts, error = excluded.error, "
                "updated_at = excluded.updated_at",
                (row["event_id"], row["channel"], row["recipient"], row["status"], row["attempts"], row["error"],
                 time.time()))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--redis-url", default="redis://127.0.0.1:6379/0")
    ap.add_argument("--db", required=True, help="SQLite file standing in for the events / notification_log tables")
    ap.add_argument("--sends", required=True, help="JSON-lines file, one line per stub send")
    ap.add_argument("--fail-telegram", action="store_true", help="Telegram stub always fails (HTTP 401)")
    ap.add_argument("--no-log-table", action="store_true", help="as if the notification_log migration is missing")
    ap.add_argument("--send-delay", type=float, default=0.05, help="seconds per stub send (a real send takes time)")
    ap.add_argument("--name", default=None, help="EVENT_CONSUMER_NAME")
    ap.add_argument("--min-idle-ms", type=int, default=None)
    ap.add_argument("--claim-interval", type=float, default=None)
    ap.add_argument("--max-deliveries", type=int, default=None)
    ap.add_argument("--start-id", default=None, help="EVENT_CONSUMER_GROUP_START_ID")
    ap.add_argument("--metrics-port", type=int, default=9101)
    ap.add_argument("--log-level", default="INFO")
    ap.add_argument("--data-dir", default=None, help="saved_images root (share it with the worker)")
    args = ap.parse_args()

    data_dir = Path(args.data_dir) if args.data_dir else Path(tempfile.mkdtemp(prefix="camera-consumer-"))
    os.environ.update(offline_env(
        data_dir, jwt_secret=DEFAULT_JWT_SECRET, log_level=args.log_level, pipeline_mode="media_server",
        hook_secret="", internal_password=DEFAULT_MEDIAMTX_INTERNAL_PASSWORD))
    os.environ.update({"REDIS_URL": args.redis_url, "EVENT_CONSUMER_METRICS_PORT": str(args.metrics_port),
                       "NOTIFY_RETRY_INITIAL_SECONDS": "0.2", "NOTIFY_RETRY_MAX_WAIT_SECONDS": "1"})
    for env, value in (("EVENT_CONSUMER_NAME", args.name), ("EVENT_CONSUMER_MIN_IDLE_MS", args.min_idle_ms),
                       ("EVENT_CONSUMER_CLAIM_INTERVAL_SECONDS", args.claim_interval),
                       ("EVENT_CONSUMER_MAX_DELIVERIES", args.max_deliveries),
                       ("EVENT_CONSUMER_GROUP_START_ID", args.start_id)):
        if value is not None:
            os.environ[env] = str(value)
    os.chdir(SERVER_DIR)
    sys.path.insert(0, str(SERVER_DIR))

    install_stubs(device_token=DEFAULT_DEVICE_TOKEN, ai=True, face=False, tag="offline-consumer")

    from app.core.logging import event_id_var
    from app.database.repositories.event_repository import EventRepository
    from app.database.repositories.notification_log_repository import NotificationLogRepository
    from app.utils.notification import GmailSender, PermanentNotifyError, TelegramSender

    db = SqliteDb(args.db, log_table=not args.no_log_table)
    EventRepository.upsert = staticmethod(db.upsert_event)
    EventRepository.update_notify_status = staticmethod(db.update_notify_status)
    NotificationLogRepository.sent = staticmethod(db.sent)
    NotificationLogRepository.record = staticmethod(db.record)

    sends_lock = threading.Lock()
    # One file per process (appends from several processes to one file are not atomic on Windows).
    sends_path = Path(args.sends)
    sends_path = sends_path.with_name(f"{sends_path.stem}-{os.getpid()}{sends_path.suffix}")

    def stub_send(channel):
        def send(self, recipient, subject, body, image_path=None):
            time.sleep(args.send_delay)
            if channel == "telegram" and args.fail_telegram:
                raise PermanentNotifyError("Telegram HTTP 401 Unauthorized")
            line = json.dumps({"event_id": event_id_var.get(), "channel": channel, "recipient": recipient,
                               "image": bool(image_path), "ts": round(time.time(), 3), "pid": os.getpid()})
            # = the provider accepted the message. No fsync: a killed process's completed writes survive
            # (only an OS crash loses them), and an fsync would widen the send → notification_log window
            # far beyond a real provider's.
            with sends_lock, open(sends_path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        return send

    GmailSender.send = stub_send("gmail")
    TelegramSender.send = stub_send("telegram")

    from app.event_consumer.main import main as consumer_main

    print(f"[offline-consumer] redis={args.redis_url} db={args.db} sends={args.sends} "
          f"fail_telegram={args.fail_telegram} log_table={not args.no_log_table}", flush=True)
    return consumer_main([])


if __name__ == "__main__":
    sys.exit(main())
