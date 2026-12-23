import time

from app.ai.trackers.track import Track
from app.utils.polygon_utils import PolygonUtils


class IntrusionManager:
    def __init__(self, hold_seconds=2.0, disappear_timeout=1.0):
        self.hold_seconds = hold_seconds
        self.disappear_timeout = disappear_timeout
        self.tracking_state = {}

    def process(self, tracked_objects: list[Track], polygons):
        now = time.time()
        events = []

        active_track_ids = set()

        for obj in tracked_objects:
            track_id = obj.track_id
            x1, y1, x2, y2 = obj.bbox

            active_track_ids.add(track_id)

            # Convert bbox → foot point
            # foot = PolygonUtils.bbox_to_footpoint(x1, y1, x2, y2)

            centroid = PolygonUtils.bbox_to_center(x1, y1, x2, y2)

            # Check all zones
            hit_zones = PolygonUtils.find_polygons_contains_point(centroid, polygons)

            # Update state
            event = self._update_state(track_id, hit_zones, now)

            if event:
                events.append(event)

        # Cleanup track IDs không còn trong frame
        self._cleanup_inactive(active_track_ids, now)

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
            st["violating_zones"] = [z["name"] for z in zones_hit]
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
                "zones": st["violating_zones"],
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
