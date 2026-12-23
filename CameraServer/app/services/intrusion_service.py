import time
from typing import Callable, Literal, Optional

from app.ai.trackers.track import Track
from app.utils.polygon_utils import PolygonUtils

Anchor = Literal["foot", "center"]


class IntrusionManager:
    """Per-track dwell timer: a track that stays inside one or more zones for ``hold_seconds`` is
    reported once (until it leaves every zone, or disappears for ``disappear_timeout``).

    ``anchor`` picks the point of the box tested against the polygons: ``foot`` (bottom centre, zones
    drawn on the floor) or ``center`` (box centre). ``clock`` defaults to ``time.time`` (wall clock).
    """

    def __init__(self, hold_seconds=2.0, disappear_timeout=1.0, anchor: Anchor = "foot",
                 clock: Optional[Callable[[], float]] = None):
        if anchor not in ("foot", "center"):
            raise ValueError(f"anchor must be 'foot' or 'center', not {anchor!r}")
        self.hold_seconds = hold_seconds
        self.disappear_timeout = disappear_timeout
        self.anchor = anchor
        self._clock = clock
        self.tracking_state = {}
        # track_id -> ids (or names) of the zones its anchor point was in at the last process() call
        self.current_zones: dict = {}

    def _now(self) -> float:
        return self._clock() if self._clock is not None else time.time()

    def anchor_point(self, bbox):
        x1, y1, x2, y2 = bbox
        if self.anchor == "foot":
            return PolygonUtils.bbox_to_footpoint(x1, y1, x2, y2)
        return PolygonUtils.bbox_to_center(x1, y1, x2, y2)

    def reset(self):
        """Forget every track (call it whenever the tracker is reset: ids restart from 1, BUG-16)."""
        self.tracking_state.clear()
        self.current_zones = {}

    def process(self, tracked_objects: list[Track], polygons):
        now = self._now()
        events = []

        active_track_ids = set()
        current_zones = {}

        for obj in tracked_objects:
            track_id = obj.track_id
            active_track_ids.add(track_id)

            hit_zones = PolygonUtils.find_polygons_contains_point(self.anchor_point(obj.bbox), polygons)
            current_zones[track_id] = [z.get("id") or z.get("name") for z in hit_zones]

            event = self._update_state(track_id, hit_zones, now)
            if event:
                event["bbox"] = tuple(obj.bbox)
                events.append(event)

        # Cleanup track IDs không còn trong frame
        self._cleanup_inactive(active_track_ids, now)
        self.current_zones = current_zones

        return events

    # --------------------------------------------------------------------------
    def _update_state(self, track_id, zones_hit, now):
        """Cập nhật trạng thái intrusion của track_id."""
        if track_id not in self.tracking_state:
            self.tracking_state[track_id] = {
                "enter_time": None,
                "violating_zones": [],
                "reported": False,
                "last_seen": now
            }

        st = self.tracking_state[track_id]
        st["last_seen"] = now

        # Nếu không trong vùng cấm → reset
        if len(zones_hit) == 0:
            st["enter_time"] = None
            st["violating_zones"] = []
            st["reported"] = False
            return None

        # Nếu mới vào vùng cấm
        if st["enter_time"] is None:
            st["enter_time"] = now
            st["violating_zones"] = [(z.get("id"), z.get("name")) for z in zones_hit]
            st["reported"] = False
            return None

        # Nếu đã báo rồi → ignore
        if st["reported"]:
            return None

        # Nếu đã ở trong vùng đủ lâu
        if now - st["enter_time"] >= self.hold_seconds:
            st["reported"] = True
            return {
                "track_id": track_id,
                "zones": [name for _, name in st["violating_zones"]],
                "zone_ids": [zid for zid, _ in st["violating_zones"]],
                "entered_at": st["enter_time"],
                "duration": now - st["enter_time"]
            }

        return None

    def _cleanup_inactive(self, active_ids, now):
        to_delete = []

        for tid, st in self.tracking_state.items():
            if tid not in active_ids:
                if now - st["last_seen"] > self.disappear_timeout:
                    to_delete.append(tid)

        for tid in to_delete:
            del self.tracking_state[tid]
