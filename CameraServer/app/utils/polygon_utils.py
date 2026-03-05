from shapely.geometry import Point


class PolygonUtils:
    @staticmethod
    def bbox_to_footpoint(x1, y1, x2, y2):
        return ((x1 + x2) / 2, y2)


    @staticmethod
    def bbox_to_center(x1, y1, x2, y2):
        return ((x1 + x2) / 2, (y1 + y2) / 2)


    @staticmethod
    def find_polygons_contains_point(point, polygons):
        pt = Point(*point)

        return [z for z in polygons if z["polygon"].contains(pt)]
