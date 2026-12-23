"""Redis message formats shared by the API, the AI worker (P2-2), the event consumer (P2-3) and the
detections relay (P2-4). Pure functions, no Redis client here. Every message carries ``v`` (schema
version, currently 1); readers must ignore fields they do not know.

Streams (Redis stream entries are flat ``field -> string`` maps):

``detections:<camera_id>`` — one entry per frame the worker processed with AI on, ``XADD MAXLEN ~ N``
(``DETECTIONS_STREAM_MAXLEN``, default 500)::

    v=1  ts=<frame time, unix seconds, 3 dp>  w=<px>  h=<px>  seq=<frame counter>
    detect=<1: boxes from a detection on this frame | 0: reused>  fps=<pipeline fps>
    tracks=<JSON list of {"id": int, "bbox_norm": [x1, y1, x2, y2] (0-1, 4 dp), "score": det conf,
            "label": str, "identity": name | null, "identity_score": float, "zones": [zone id, ...]}>

``events`` — one entry per intrusion event accepted by the dedupe (``EVENTS_STREAM_MAXLEN``)::

    v=1  event_id=<uuid>  type=intrusion  camera_id  user_id  ts=<detected_at, unix seconds>
    snapshot_path=<relative to SAVED_IMAGES_PATH, '' if not saved>
    payload=<JSON: IntrusionEvent.to_row() + detected_at + bbox>

    Read by the ``notifier`` consumer group (P2-3, ``python -m app.event_consumer``).

``events:dlq`` — dead letters of that group (``EVENTS_DLQ_MAXLEN``): the original fields plus
``dlq_reason`` (max_deliveries | invalid), ``dlq_source_id`` (entry id in ``events``),
``dlq_deliveries``, ``dlq_consumer``, ``dlq_ts``, ``dlq_error``, ``dlq_notify_status`` (JSON, per
channel). ``python -m app.event_consumer --replay-dlq`` puts the original fields back on ``events``.

Pub/sub channel ``control`` (API → worker, fire-and-forget; a worker that (re)subscribes reloads its
state, so a missed message is repaired then)::

    {"v": 1, "type": "zones_updated", "camera_id": ..., "ts": ..., "zones": [zone rows] (optional)}
    {"v": 1, "type": "embeddings_updated", "camera_id": ..., "ts": ...}
    {"v": 1, "type": "features_changed", "camera_id": ..., "ts": ...,
     "person_detection_enabled": bool (optional), "face_recognition_enabled": bool (optional)}
"""

import json
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

SCHEMA_VERSION = 1

DETECTIONS_STREAM_PREFIX = "detections:"
EVENTS_STREAM = "events"
EVENTS_DLQ_STREAM = "events:dlq"
EVENTS_GROUP = "notifier"
DLQ_PREFIX = "dlq_"
CONTROL_CHANNEL = "control"

ZONES_UPDATED = "zones_updated"
EMBEDDINGS_UPDATED = "embeddings_updated"
FEATURES_CHANGED = "features_changed"
CONTROL_TYPES = frozenset({ZONES_UPDATED, EMBEDDINGS_UPDATED, FEATURES_CHANGED})


class MessageError(ValueError):
    """A message that cannot be decoded (wrong type, missing field, bad JSON)."""


def detections_stream(camera_id: str) -> str:
    return f"{DETECTIONS_STREAM_PREFIX}{camera_id}"


def _text(value) -> str:
    return value.decode("utf-8") if isinstance(value, (bytes, bytearray)) else str(value)


def _fields(raw: dict) -> dict:
    """Redis returns bytes keys/values unless decode_responses=True: accept both."""
    return {_text(k): _text(v) for k, v in raw.items()}


# ------------------------------------------------------------------------------------- detections

def encode_detections(result) -> dict:
    """``FrameResult`` → stream entry fields."""
    w, h = max(1, result.width), max(1, result.height)
    tracks = []
    for t in result.tracks:
        x1, y1, x2, y2 = t.track.bbox
        tracks.append({
            "id": int(t.track.track_id),
            "bbox_norm": [round(x1 / w, 4), round(y1 / h, 4), round(x2 / w, 4), round(y2 / h, 4)],
            "score": round(float(t.track.conf), 3),
            "label": t.label,
            "identity": t.identity,
            "identity_score": round(float(t.identity_score), 3),
            "zones": [str(z) for z in t.zones],
        })
    return {
        "v": str(SCHEMA_VERSION),
        "ts": f"{result.ts:.3f}",
        "w": str(w),
        "h": str(h),
        "seq": str(int(result.seq)),
        "detect": "1" if result.detect else "0",
        "fps": f"{float(result.fps):.1f}",
        "tracks": json.dumps(tracks, separators=(",", ":"), ensure_ascii=False),
    }


def decode_detections(raw: dict) -> dict:
    """Stream entry fields → ``{"v", "ts", "w", "h", "seq", "detect", "fps", "tracks": [...]}``."""
    f = _fields(raw)
    try:
        return {
            "v": int(f.get("v", SCHEMA_VERSION)),
            "ts": float(f["ts"]),
            "w": int(f["w"]),
            "h": int(f["h"]),
            "seq": int(f.get("seq", 0)),
            "detect": f.get("detect", "1") == "1",
            "fps": float(f.get("fps", 0.0)),
            "tracks": json.loads(f.get("tracks") or "[]"),
        }
    except (KeyError, ValueError, TypeError) as e:
        raise MessageError(f"bad detections entry: {e}") from e


# ------------------------------------------------------------------------------------- events

def _iso(value) -> Optional[str]:
    return value.isoformat() if isinstance(value, datetime) else value


def event_payload(event) -> dict:
    """JSON-able description of an ``IntrusionEvent`` (the ``events`` row + detected_at + bbox)."""
    row = event.to_row()
    row["detected_at"] = _iso(event.detected_at)
    row["bbox"] = [int(v) for v in event.bbox] if event.bbox is not None else None
    return row


def encode_event(event) -> dict:
    """``IntrusionEvent`` (snapshot already saved) → ``events`` stream entry fields."""
    return {
        "v": str(SCHEMA_VERSION),
        "event_id": event.id,
        "type": event.type,
        "camera_id": event.camera_id,
        "user_id": event.user_id or "",
        "ts": f"{event.detected_at.timestamp():.3f}",
        "snapshot_path": event.snapshot_path or "",
        "payload": json.dumps(event_payload(event), separators=(",", ":"), ensure_ascii=False, default=str),
    }


def decode_event(raw: dict):
    """``events`` stream entry → ``IntrusionEvent`` (frame None, snapshot_path set) for P2-3."""
    from app.services.event_sink import IntrusionEvent

    f = _fields(raw)
    try:
        p = json.loads(f["payload"])
        return IntrusionEvent(
            camera_id=p["camera_id"],
            user_id=p.get("user_id"),
            track_id=int(p.get("track_id") or 0),
            zone_ids=list(p.get("zone_ids") or []),
            zone_names=list(p.get("zone_names") or []),
            identity_name=p.get("identity_name"),
            identity_score=float(p.get("identity_score") or 0.0),
            started_at=datetime.fromisoformat(p["started_at"]),
            detected_at=datetime.fromisoformat(p.get("detected_at") or p["started_at"]),
            bbox=tuple(p["bbox"]) if p.get("bbox") else None,
            id=f["event_id"],
            type=f.get("type", p.get("type", "intrusion")),
            snapshot_path=f.get("snapshot_path") or None,
            notify_status=dict(p.get("notify_status") or {}),
        )
    except (KeyError, ValueError, TypeError) as e:
        raise MessageError(f"bad events entry: {e}") from e


def encode_dlq(fields: dict, *, reason: str, source_id: str, deliveries: int, consumer: str,
               error: Optional[str] = None, notify_status: Optional[dict] = None) -> dict:
    """``events`` entry (raw fields) → ``events:dlq`` entry fields."""
    out = {k: v for k, v in _fields(fields or {}).items() if not k.startswith(DLQ_PREFIX)}
    out.update({
        "dlq_reason": reason,
        "dlq_source_id": _text(source_id),
        "dlq_deliveries": str(int(deliveries)),
        "dlq_consumer": consumer,
        "dlq_ts": f"{time.time():.3f}",
        "dlq_error": (error or "")[:500],
        "dlq_notify_status": json.dumps(notify_status or {}, separators=(",", ":"), ensure_ascii=False, default=str),
    })
    return out


def dlq_original(fields: dict) -> dict:
    """``events:dlq`` entry → the original ``events`` fields (for a replay)."""
    return {k: v for k, v in _fields(fields).items() if not k.startswith(DLQ_PREFIX)}


# ------------------------------------------------------------------------------------- control

@dataclass
class ControlMessage:
    type: str
    camera_id: str
    data: dict = field(default_factory=dict)   # type-specific fields (zones, feature flags)
    ts: float = field(default_factory=time.time)

    def encode(self) -> str:
        return json.dumps({"v": SCHEMA_VERSION, "type": self.type, "camera_id": self.camera_id,
                           "ts": round(self.ts, 3), **self.data},
                          separators=(",", ":"), ensure_ascii=False, default=str)

    @classmethod
    def decode(cls, raw) -> "ControlMessage":
        try:
            obj = json.loads(_text(raw))
        except ValueError as e:
            raise MessageError(f"control message is not JSON: {e}") from e
        if not isinstance(obj, dict):
            raise MessageError("control message must be a JSON object")
        mtype, camera_id = obj.pop("type", None), obj.pop("camera_id", None)
        if mtype not in CONTROL_TYPES:
            raise MessageError(f"unknown control message type {mtype!r}")
        if not isinstance(camera_id, str) or not camera_id:
            raise MessageError("control message without camera_id")
        obj.pop("v", None)
        ts = obj.pop("ts", None)
        try:
            ts = float(ts) if ts is not None else time.time()
        except (TypeError, ValueError):
            ts = time.time()
        if mtype == FEATURES_CHANGED:
            for key in ("person_detection_enabled", "face_recognition_enabled"):
                if key in obj and not isinstance(obj[key], bool):
                    raise MessageError(f"{key} must be a boolean")
        if mtype == ZONES_UPDATED and "zones" in obj and not isinstance(obj["zones"], list):
            raise MessageError("zones must be a list")
        return cls(mtype, camera_id, obj, ts)


def zones_updated(camera_id: str, zones: Optional[list] = None) -> ControlMessage:
    return ControlMessage(ZONES_UPDATED, camera_id, {} if zones is None else {"zones": list(zones)})


def embeddings_updated(camera_id: str) -> ControlMessage:
    return ControlMessage(EMBEDDINGS_UPDATED, camera_id)


def features_changed(camera_id: str, *, person_detection: Optional[bool] = None,
                     face_recognition: Optional[bool] = None) -> ControlMessage:
    data = {}
    if person_detection is not None:
        data["person_detection_enabled"] = bool(person_detection)
    if face_recognition is not None:
        data["face_recognition_enabled"] = bool(face_recognition)
    return ControlMessage(FEATURES_CHANGED, camera_id, data)
