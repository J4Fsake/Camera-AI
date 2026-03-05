import threading
from shapely.geometry import Polygon


from app.database.repositories.restricted_zone_repository import RestrictedZoneRepository

class RestrictedZoneService:
    def __init__(self):
        self._zones_cache = {}
        self._lock = threading.Lock()


    def get_zones(self, camera_id: str):
        with self._lock:
            return self._zones_cache.get(camera_id, [])


    def load_zones(self, camera_id: str):
        zones = RestrictedZoneRepository.get_by_camera_id(camera_id)
        with self._lock:
            self._zones_cache[camera_id] = zones


    @staticmethod
    def process_zones(height, width, zones):
        scaled_zones = RestrictedZoneService.scale_zones_and_normalize(height, width, zones)

        polygons = RestrictedZoneService.convert_to_polygon(scaled_zones)

        return polygons


    @staticmethod
    def scale_zones_and_normalize(height, width, zones):
        scaled = []

        for zone in zones:
            polygon = zone.get("polygon_points", [])
            if not polygon:
                continue

            scaled_polygon = []

            for p in polygon:
                if isinstance(p, dict):
                    x = p["x"]
                    y = p["y"]
                else:
                    x, y = p[0], p[1]

                px = int(x * width)
                py = int(y * height)

                scaled_polygon.append((px, py))

            new_zone = {
                **zone,
                "polygon_points": scaled_polygon
            }

            scaled.append(new_zone)

        return scaled


    @staticmethod
    def convert_to_polygon(zones):
        list_polygons = []

        for zone in zones:
            polygon_points = zone.get("polygon_points", [])

            if not polygon_points:
                continue

            try:
                poly = Polygon(polygon_points)
            except Exception:
                continue

            new_zone = {
                **zone,
                "polygon": poly
            }

            list_polygons.append(new_zone)

        return list_polygons
