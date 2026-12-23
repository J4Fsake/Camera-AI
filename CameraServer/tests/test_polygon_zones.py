import pytest
from shapely.geometry import Polygon

from app.services.restricted_zone_service import RestrictedZoneService
from app.utils.polygon_utils import PolygonUtils


def test_bbox_points():
    assert PolygonUtils.bbox_to_footpoint(0, 0, 10, 20) == (5, 20)
    assert PolygonUtils.bbox_to_center(0, 0, 10, 20) == (5, 10)


def test_find_polygons_contains_point():
    zones = [
        {"name": "a", "polygon": Polygon([(0, 0), (10, 0), (10, 10), (0, 10)])},
        {"name": "b", "polygon": Polygon([(20, 20), (30, 20), (30, 30), (20, 30)])},
    ]
    assert [z["name"] for z in PolygonUtils.find_polygons_contains_point((5, 5), zones)] == ["a"]
    assert PolygonUtils.find_polygons_contains_point((15, 15), zones) == []


def test_scale_zones_dict_and_list_points():
    zones = [
        {"name": "d", "polygon_points": [{"x": 0.5, "y": 0.5}, {"x": 1, "y": 0}, {"x": 1, "y": 1}]},
        {"name": "l", "polygon_points": [[0, 0], [0.5, 0], [0.5, 0.5]]},
        {"name": "empty", "polygon_points": []},
    ]
    scaled = RestrictedZoneService.scale_zones_and_normalize(height=100, width=200, zones=zones)
    assert [z["name"] for z in scaled] == ["d", "l"]
    assert scaled[0]["polygon_points"] == [(100, 50), (200, 0), (200, 100)]
    assert scaled[1]["polygon_points"] == [(0, 0), (100, 0), (100, 50)]


def test_process_zones_builds_polygons():
    zones = [{"name": "z", "polygon_points": [[0, 0], [1, 0], [1, 1], [0, 1]]}]
    polys = RestrictedZoneService.process_zones(100, 200, zones)
    assert len(polys) == 1
    assert polys[0]["polygon"].contains(Polygon([(0, 0), (200, 0), (200, 100)]).centroid)
    assert polys[0]["name"] == "z"


@pytest.mark.parametrize("zones", [[], [{"name": "x"}]])
def test_process_zones_empty(zones):
    assert RestrictedZoneService.process_zones(10, 10, zones) == []
