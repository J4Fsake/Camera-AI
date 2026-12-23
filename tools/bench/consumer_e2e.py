"""End-to-end check of the event consumer (P2-3): no lost event, no duplicate notification, DLQ.

Publishes synthetic intrusion events to the ``events`` stream (same encoding as the AI worker), while
an offline consumer (``run_consumer_offline.py``: SQLite instead of Supabase, stub senders writing a
JSON line per send) processes them, and interrupts the consumer mid-stream. Then waits until the group
has nothing pending and counts the stub sends per ``(event_id, channel, recipient)``.

Consumers (``--backend``):
* ``host``: ``run_consumer_offline.py`` subprocess(es); ``--kill`` = hard kill (TerminateProcess / SIGKILL).
* ``compose``: the ``event-consumer`` compose service (started by you with an override that runs
  ``run_consumer_offline.py`` and shares ``--work-dir``); ``--kill`` = ``docker compose kill -s SIGKILL``,
  ``--stop`` = ``docker compose stop`` (SIGTERM, graceful). ``--compose-args`` = the -p/-f options.

    python tools/bench/consumer_e2e.py --redis-url redis://127.0.0.1:6390/0 --events 200 --rate 40 --kill 2
    python tools/bench/consumer_e2e.py --redis-url ... --events 20 --fail-telegram --max-deliveries 3
"""

import argparse
import json
import os
import shlex
import subprocess
import sys
import time
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SERVER_DIR = REPO / "CameraServer"
RUNNER = Path(__file__).resolve().parent / "run_consumer_offline.py"

os.environ.setdefault("SUPABASE_URL", "http://127.0.0.1:9")
os.environ.setdefault("SUPABASE_KEY", "offline")
sys.path.insert(0, str(SERVER_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from bench_common import BENCH_USER_ID as USER  # noqa: E402  (offline_stubs: 2 accounts, gmail + telegram)

CAM = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
RECIPIENTS = 2


def make_fields():
    from app.messaging.schemas import encode_event
    from app.services.event_sink import IntrusionEvent

    now = datetime.now(timezone.utc)
    ev = IntrusionEvent(camera_id=CAM, user_id=USER, track_id=1, zone_ids=[], zone_names=["bench"],
                        identity_name=None, identity_score=0.0, started_at=now, detected_at=now)
    return ev.id, encode_event(ev)


class HostBackend:
    def __init__(self, args, work: Path):
        self.args, self.work = args, work
        self.procs = {}

    def start(self, name):
        cmd = [sys.executable, str(RUNNER), "--redis-url", self.args.redis_url, "--db", str(self.work / "db.sqlite"),
               "--sends", str(self.work / "sends.jsonl"), "--name", name,
               "--min-idle-ms", str(self.args.min_idle_ms), "--claim-interval", "1",
               "--max-deliveries", str(self.args.max_deliveries), "--start-id", "0",
               "--metrics-port", str(self.port(name)), "--log-level", "WARNING",
               "--send-delay", str(self.args.send_delay)]
        if self.args.fail_telegram:
            cmd.append("--fail-telegram")
        log = open(self.work / f"{name}.log", "a", encoding="utf-8")
        env = {**os.environ, "PYTHONUTF8": "1"}
        self.procs[name] = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, env=env)

    def port(self, name):
        return 9301 + int(name.rsplit("-", 1)[-1])

    def healthy(self, name):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{self.port(name)}/healthz", timeout=1) as r:
                return r.status == 200
        except Exception:
            return False

    def kill(self, name):
        self.procs[name].kill()          # hard kill: no handler runs, nothing is ACKed
        self.procs[name].wait(10)

    def stop(self, name):
        self.kill(name)                  # no portable SIGTERM for a console child on Windows

    def stop_all(self):
        for p in self.procs.values():
            if p.poll() is None:
                p.kill()
                p.wait(10)


class ComposeBackend:
    def __init__(self, args, work: Path):
        self.args, self.work = args, work
        self.base = ["docker", "compose", *shlex.split(args.compose_args)]

    def _run(self, *cmd):
        subprocess.run([*self.base, *cmd], check=True, capture_output=True, text=True, timeout=120)

    def start(self, name):
        self._run("start", "event-consumer")

    def healthy(self, name):
        out = subprocess.run([*self.base, "exec", "-T", "event-consumer", "python", "-c",
                              "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:9101/healthz',"
                              "timeout=2).status)"], capture_output=True, text=True, timeout=30)
        return out.stdout.strip() == "200"

    def kill(self, name):
        self._run("kill", "-s", "SIGKILL", "event-consumer")

    def stop(self, name):
        self._run("stop", "event-consumer")   # SIGTERM: finishes the current batch

    def stop_all(self):
        pass


def wait(cond, timeout, step=0.2):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(step)
    return cond()


def read_sends(path: Path):
    """All ``<stem>-<pid>.jsonl`` files written by the consumer processes."""
    out = []
    for f in sorted(path.parent.glob(f"{path.stem}-*{path.suffix}")):
        for line in f.read_text(encoding="utf-8").splitlines():
            try:
                out.append(json.loads(line))
            except ValueError:
                pass   # a line cut by the hard kill
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--redis-url", default="redis://127.0.0.1:6390/0")
    ap.add_argument("--backend", choices=["host", "compose"], default="host")
    ap.add_argument("--compose-args", default="", help="compose backend: e.g. '-p p23 -f docker-compose.yml -f o.yml'")
    ap.add_argument("--work-dir", default=None, help="db.sqlite + sends.jsonl (compose: the mounted dir)")
    ap.add_argument("--events", type=int, default=200)
    ap.add_argument("--rate", type=float, default=40.0, help="events per second")
    ap.add_argument("--consumers", type=int, default=1, help="host backend: consumers in the group")
    ap.add_argument("--kill", type=int, default=0, help="hard-kill + restart consumer-1 this many times mid-stream")
    ap.add_argument("--stop", type=int, default=0, help="graceful stop (SIGTERM) + restart this many times")
    ap.add_argument("--fail-telegram", action="store_true")
    ap.add_argument("--max-deliveries", type=int, default=3)
    ap.add_argument("--min-idle-ms", type=int, default=1500)
    ap.add_argument("--send-delay", type=float, default=0.02)
    ap.add_argument("--timeout", type=float, default=180)
    ap.add_argument("--json", default=None, help="write the summary here")
    args = ap.parse_args()

    import redis

    r = redis.Redis.from_url(args.redis_url)
    work = Path(args.work_dir) if args.work_dir else Path(os.environ.get("TEMP", "/tmp")) / f"p23-e2e-{uuid.uuid4().hex[:6]}"
    work.mkdir(parents=True, exist_ok=True)
    if args.backend == "host":
        r.delete("events", "events:dlq")
        for f in ("db.sqlite", "db.sqlite-wal", "db.sqlite-shm", *[x.name for x in work.glob("sends-*.jsonl")]):
            (work / f).unlink(missing_ok=True)
    backend = HostBackend(args, work) if args.backend == "host" else ComposeBackend(args, work)
    dlq_before = r.xlen("events:dlq")
    names = [f"consumer-{i + 1}" for i in range(args.consumers)]
    t0 = time.monotonic()
    try:
        for n in names:
            backend.start(n)
        if not wait(lambda: all(backend.healthy(n) for n in names), 90):
            print("consumer did not become healthy", file=sys.stderr)
            return 1

        interruptions = ["kill"] * args.kill + ["stop"] * args.stop
        marks = {int(args.events * (i + 1) / (len(interruptions) + 1)): kind for i, kind in enumerate(interruptions)}
        ids, interrupted = [], []
        period = 1.0 / args.rate
        for i in range(args.events):
            eid, fields = make_fields()
            r.xadd("events", fields, maxlen=10000, approximate=True)
            ids.append(eid)
            if i in marks:
                kind = marks[i]
                in_flight = len(read_sends(work / "sends.jsonl"))
                (backend.kill if kind == "kill" else backend.stop)(names[0])
                interrupted.append({"kind": kind, "after_events": i + 1, "sends_so_far": in_flight})
                backend.start(names[0])
            time.sleep(period)

        def drained():
            info = r.xinfo_groups("events")
            g = next((g for g in info if g["name"] in (b"notifier", "notifier")), None)
            return g is not None and g["pending"] == 0 and g["lag"] in (0, None)

        ok = wait(drained, args.timeout, 0.5)
        elapsed = time.monotonic() - t0
    finally:
        backend.stop_all()

    sends = read_sends(work / "sends.jsonl")
    per_key, per_event = {}, {}
    for s in sends:
        key = (s["event_id"], s["channel"], s["recipient"])
        per_key[key] = per_key.get(key, 0) + 1
        per_event.setdefault(s["event_id"], set()).add((s["channel"], s["recipient"]))
    published = set(ids)
    dlq = r.xrange("events:dlq")[dlq_before:] if r.xlen("events:dlq") > dlq_before else []
    dlq_ids = {e[1][b"event_id"].decode() for e in dlq}
    expected = RECIPIENTS if not args.fail_telegram else 1
    lost = sorted(e for e in published if len(per_event.get(e, ())) < expected and e not in dlq_ids)
    if args.fail_telegram:
        lost = sorted(e for e in published if len(per_event.get(e, ())) < 1)
    duplicates = {"|".join(k): n for k, n in per_key.items() if n > 1}
    pending = next((g["pending"] for g in r.xinfo_groups("events") if g["name"] in (b"notifier", "notifier")), None)
    summary = {
        "backend": args.backend, "events": len(published), "consumers": args.consumers,
        "interruptions": interrupted, "drained": ok, "seconds": round(elapsed, 1),
        "sends": len(sends), "expected_sends": len(published) * expected,
        "events_with_all_sends": sum(1 for e in published if len(per_event.get(e, ())) >= expected),
        "lost_events": len(lost), "duplicate_sends": sum(n - 1 for n in per_key.values() if n > 1),
        "duplicate_keys": list(duplicates)[:10], "pending_after": pending,
        "dlq_entries": len(dlq), "dlq_events_distinct": len(dlq_ids),
        "dlq_reasons": sorted({e[1][b"dlq_reason"].decode() for e in dlq}),
        "dlq_deliveries": sorted({int(e[1][b"dlq_deliveries"]) for e in dlq}),
        "telegram_sends": sum(1 for s in sends if s["channel"] == "telegram"),
        "gmail_sends": sum(1 for s in sends if s["channel"] == "gmail"),
        "work_dir": str(work),
    }
    print(json.dumps(summary, indent=2))
    if args.json:
        Path(args.json).write_text(json.dumps(summary, indent=2), encoding="utf-8")
    good = ok and not lost and not duplicates
    if args.fail_telegram:
        good = good and summary["dlq_events_distinct"] == len(published) and summary["telegram_sends"] == 0
    return 0 if good else 1


if __name__ == "__main__":
    sys.exit(main())
