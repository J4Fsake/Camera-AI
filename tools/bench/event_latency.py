"""Event -> notification latency (P4-3): from ``events.started_at`` (the person entered the zone) to the
instant the notification provider accepted the message (stub senders log that instant).

Two sources, same output:

* new architecture (event consumer, ``run_consumer_offline.py``): the SQLite file standing in for the
  ``events`` table + the ``sends-<pid>.jsonl`` files of the stub senders;
* legacy in-process delivery (``run_server_offline.py --event-log F``): one JSON-lines file with
  ``kind: event`` and ``kind: send`` lines.

    python tools/bench/event_latency.py --sqlite consumer.sqlite --sends 'sends-*.jsonl'
    python tools/bench/event_latency.py --legacy-log events.jsonl

Per event: ``first`` = first channel delivered, ``last`` = every channel delivered (what the owner waits
for). ``started_at`` already includes the intrusion hold time (``INTRUSION_HOLD_SECONDS``, 2 s), so the
processing part is ``latency - hold``. Sender and server share the machine clock (containers share the VM
clock).
"""

import argparse
import glob
import json
import sqlite3
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from bench_common import percentile  # noqa: E402


def _epoch(iso: str) -> float:
    return datetime.fromisoformat(iso).timestamp()


def _read_jsonl(paths):
    out = []
    for p in paths:
        with open(p, encoding="utf-8") as f:
            out.extend(json.loads(line) for line in f if line.strip())
    return out


def from_consumer(sqlite_path: str, sends_glob: str) -> list[dict]:
    """[{id, started_at, first, last, sends}] for events with at least one send."""
    conn = sqlite3.connect(f"file:{sqlite_path}?mode=ro", uri=True)
    started = {}
    for event_id, row in conn.execute("SELECT id, row FROM events"):
        started[event_id] = _epoch(json.loads(row)["started_at"])
    sends = defaultdict(list)
    for s in _read_jsonl(sorted(glob.glob(sends_glob))):
        sends[s["event_id"]].append(s["ts"])
    return _rows(started, sends)


def from_legacy_log(path: str) -> list[dict]:
    """Legacy in-process delivery. Sends carry the event id when the sender runs inside the event's log
    context; otherwise they are matched in order (single event worker per camera: the next sends after
    an event's insert belong to it)."""
    lines = _read_jsonl([path])
    started = {ln["id"]: _epoch(ln["started_at"]) for ln in lines if ln["kind"] == "event"}
    sends = defaultdict(list)
    current = None
    for ln in lines:
        if ln["kind"] == "event":
            current = ln["id"]
        elif ln["kind"] == "send":
            sends[ln.get("event_id") or current].append(ln["ts"])
    return _rows(started, sends)


def _rows(started, sends):
    rows = []
    for event_id, t0 in started.items():
        ts = sends.get(event_id)
        if ts:
            rows.append({"id": event_id, "started_at": t0, "first": min(ts) - t0, "last": max(ts) - t0,
                         "sends": len(ts)})
    return rows


def summarize(rows: list[dict], total_events: int | None = None) -> dict:
    last = [r["last"] for r in rows]
    first = [r["first"] for r in rows]
    r1 = lambda v: None if v is None else round(v, 3)  # noqa: E731
    return {
        "events_with_sends": len(rows),
        "events_total": total_events,
        "started_to_last_send_s": {"p50": r1(percentile(last, 0.5)), "p95": r1(percentile(last, 0.95)),
                                   "max": r1(max(last)) if last else None},
        "started_to_first_send_s": {"p50": r1(percentile(first, 0.5)), "p95": r1(percentile(first, 0.95))},
        "sends_per_event": sorted({r["sends"] for r in rows}),
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sqlite")
    ap.add_argument("--sends", help="glob of the stub sends files (consumer mode)")
    ap.add_argument("--legacy-log")
    ap.add_argument("--json", help="write the summary here")
    args = ap.parse_args()
    if args.legacy_log:
        rows = from_legacy_log(args.legacy_log)
    elif args.sqlite and args.sends:
        rows = from_consumer(args.sqlite, args.sends)
    else:
        ap.error("pass --legacy-log, or --sqlite and --sends")
    summary = summarize(rows)
    print(json.dumps(summary, indent=2))
    if args.json:
        Path(args.json).write_text(json.dumps({**summary, "rows": rows}, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
