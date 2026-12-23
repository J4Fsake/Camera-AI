"""Where recorded segments are listed: ``meta.json`` per day folder and the ``recordings`` table (P1-6).

* ``meta.json`` (``recordings/<camera>/<YYYY-MM-DD>/meta.json``) stays the local source of truth: it
  is written by the camera's encoder thread only (one writer per camera), atomically (tmp file +
  ``os.replace``), so a reader never sees half a file.
* ``public.recordings`` is the index the website / other servers can query. It is optional until the
  migration is applied: every DB failure is logged once per operation (not per segment or frame) and
  the API falls back to ``meta.json``.

Segment entries (meta.json and API) look like::

    {"file": "record_120000.mp4", "start": "12:00:00", "end": "12:00:59",
     "started_at": "2026-12-23T12:00:00.012000+07:00", "ended_at": "...", "duration_ms": 59988,
     "size_bytes": 1234567, "codec": "h264"}

``start``/``end`` (server-local ``HH:MM:SS``) are kept for older clients; entries written before
P1-6 only have those, and the API derives ``started_at``/``ended_at`` from them.
"""

import json
import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Optional

logger = logging.getLogger(__name__)

META_FILE = "meta.json"


# ====================================================================== meta.json

def read_meta(day_dir) -> list[dict]:
    try:
        with open(os.path.join(day_dir, META_FILE), "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return []
    return [item for item in data if isinstance(item, dict)] if isinstance(data, list) else []


def upsert_meta_entry(day_dir, entry: dict) -> None:
    """Insert or replace (by ``file``) one entry of ``day_dir/meta.json``, atomically.

    Single writer per camera (its encoder thread), so read-modify-write needs no lock; readers only
    ever see the old or the new file.
    """
    data = read_meta(day_dir)
    for i, item in enumerate(data):
        if item.get("file") == entry["file"]:
            data[i] = entry
            break
    else:
        data.append(entry)

    path = os.path.join(day_dir, META_FILE)
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    # Windows: os.replace fails while a reader has the target open; readers are quick, retry briefly.
    for attempt in range(10):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 9:
                raise
            time.sleep(0.02)


# ====================================================================== DB failures: log once

class _FailureLog:
    """Logs the first failure of each operation, then stays quiet until that operation works again."""

    def __init__(self):
        self._failing: set[str] = set()
        self._lock = threading.Lock()

    def failed(self, op: str, exc: BaseException) -> None:
        with self._lock:
            first = op not in self._failing
            self._failing.add(op)
        if first:
            logger.warning(
                "recordings table: %s failed (%s: %s); using meta.json only. Further failures of this "
                "operation are not logged until it succeeds (is the P1-6 migration applied?)",
                op, type(exc).__name__, exc,
            )
        else:
            logger.debug("recordings table: %s failed again: %s", op, exc)

    def ok(self, op: str) -> None:
        with self._lock:
            if op not in self._failing:
                return
            self._failing.discard(op)
        logger.info("recordings table: %s works again", op)


db_failures = _FailureLog()


def _default_repo():
    from app.database.repositories.recording_repository import RecordingRepository

    return RecordingRepository


def safe_db(op: str, fn: Callable, *args, default=None):
    """``fn(*args)``; on any error log once (per ``op``) and return ``default``."""
    try:
        result = fn(*args)
    except Exception as e:   # network, missing table, RLS, ... all mean "no DB index right now"
        db_failures.failed(op, e)
        return default
    db_failures.ok(op)
    return result


_executor: Optional[ThreadPoolExecutor] = None
_executor_lock = threading.Lock()


def _submit_background(fn: Callable) -> None:
    """One shared thread for every camera's DB writes: FIFO, so a segment's insert runs before its
    update, and a slow Supabase never blocks an encoder thread."""
    global _executor
    with _executor_lock:
        if _executor is None:
            _executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="recordings-db")
        executor = _executor
    executor.submit(fn)


class RecordingStore:
    """DB side of a camera's segments. ``submit`` runs a callable later (default: background thread)."""

    def __init__(self, repo=None, submit: Optional[Callable[[Callable], None]] = None):
        self._repo = repo
        self._submit = submit or _submit_background

    @property
    def repo(self):
        if self._repo is None:
            self._repo = _default_repo()
        return self._repo

    def opened(self, row: dict) -> None:
        self._later("insert", lambda: safe_db("insert", self.repo.insert, row))

    def closed(self, recording_id: str, fields: dict) -> None:
        self._later("update", lambda: safe_db("update", self.repo.update, recording_id, fields))

    def _later(self, op: str, fn: Callable) -> None:
        try:
            self._submit(fn)
        except Exception as e:   # e.g. executor already shut down at interpreter exit
            db_failures.failed(op, e)


# ====================================================================== API side

def _parse_ts(value) -> Optional[datetime]:
    if not value or not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt.astimezone()   # aware → server-local zone; naive is taken as server-local


def _hms(dt: datetime) -> str:
    return dt.astimezone().strftime("%H:%M:%S")


def _legacy_times(day: str, entry: dict) -> tuple[Optional[datetime], Optional[datetime]]:
    """Pre-P1-6 entries: server-local ``day`` + ``HH:MM:SS``. A segment that ran past midnight (the
    old writer did not rotate on day change) has ``end < start``."""
    try:
        start = datetime.strptime(f"{day} {entry['start']}", "%Y-%m-%d %H:%M:%S").astimezone()
        end = datetime.strptime(f"{day} {entry['end']}", "%Y-%m-%d %H:%M:%S").astimezone()
    except (KeyError, TypeError, ValueError):
        return None, None
    if end < start:
        end += timedelta(days=1)
    return start, end


def _normalize(entry: dict, day: str) -> Optional[dict]:
    """Complete entry (finished segment) in API form, or None if it is still open / malformed."""
    file = entry.get("file")
    if not file:
        return None
    started, ended = _parse_ts(entry.get("started_at")), _parse_ts(entry.get("ended_at"))
    if started is None or ended is None:
        if entry.get("start") is None or entry.get("end") is None:
            return None    # still recording (or crashed mid-segment, see REVIEW BUG-19)
        started, ended = _legacy_times(day, entry)
        if started is None:
            return None
    duration_ms = entry.get("duration_ms")
    if duration_ms is None:
        duration_ms = int(round((ended - started).total_seconds() * 1000))
    return {
        "file": file,
        "start": _hms(started),
        "end": _hms(ended),
        "started_at": started.isoformat(),
        "ended_at": ended.isoformat(),
        "duration_ms": int(duration_ms),
        "size_bytes": entry.get("size_bytes"),
        "codec": entry.get("codec"),
    }


def day_segments(camera_id: str, day: str, day_dir: Path, repo=None) -> Optional[list[dict]]:
    """Finished segments of one day, oldest first: DB rows merged with ``meta.json`` (by file name;
    a finished DB row wins). Only files that exist on disk are listed. ``None`` = no data at all."""
    repo = repo or _default_repo()
    rows = safe_db("list_day", repo.list_day, camera_id, day, default=None)
    meta_exists = (day_dir / META_FILE).is_file()
    if not rows and not meta_exists:
        return None

    merged: dict[str, dict] = {}
    for item in read_meta(day_dir):
        seg = _normalize(item, day)
        if seg:
            merged[seg["file"]] = seg
    for row in rows or []:
        path = row.get("path") or ""
        prefix, _, file = path.partition("/")
        if prefix != day or not file:
            continue
        seg = _normalize({**row, "file": file}, day)
        if seg:
            merged[file] = seg

    segments = [s for s in merged.values() if (day_dir / s["file"]).is_file()]
    segments.sort(key=lambda s: s["started_at"])
    return segments


def list_days(cam_dir: Path) -> list[str]:
    """Day folders with recordings, newest first. The folders on this server's disk are what can be
    played, so they are listed directly (the DB index adds nothing here and would hide a day whose
    rows could not be written)."""
    if not cam_dir.is_dir():
        return []
    return sorted((p.name for p in cam_dir.iterdir() if p.is_dir()), reverse=True)


def delete_day_rows(camera_id: str, day: str, repo=None) -> None:
    repo = repo or _default_repo()
    safe_db("delete_day", repo.delete_day, camera_id, day)
