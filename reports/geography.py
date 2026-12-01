import json
from functools import lru_cache
from pathlib import Path
from typing import TypeAlias

Position: TypeAlias = tuple[float, float]
Ring: TypeAlias = tuple[Position, ...]
Polygon: TypeAlias = tuple[Ring, ...]
MultiPolygon: TypeAlias = tuple[Polygon, ...]

BOUNDARY_FILE = Path(__file__).resolve().parent / "data" / "pehuajo_boundary.geojson"
PEHUAJO_DEPARTMENT_ID = "06609"
_BOUNDARY_TOLERANCE = 1e-10


@lru_cache(maxsize=1)
def _load_pehuajo_boundary() -> MultiPolygon:
    with BOUNDARY_FILE.open(encoding="utf-8") as boundary_file:
        feature_collection = json.load(boundary_file)

    features = feature_collection.get("features")
    if not isinstance(features, list) or len(features) != 1:
        raise ValueError("El GeoJSON debe contener un único polígono de Pehuajó.")

    feature = features[0]
    if feature.get("properties", {}).get("in1") != PEHUAJO_DEPARTMENT_ID:
        raise ValueError("El GeoJSON no corresponde al partido de Pehuajó.")

    geometry = feature.get("geometry", {})
    if geometry.get("type") != "MultiPolygon":
        raise ValueError("La geometría oficial de Pehuajó no es un MultiPolygon.")

    coordinates = geometry.get("coordinates")
    if not isinstance(coordinates, list) or not coordinates:
        raise ValueError("El GeoJSON no contiene coordenadas para Pehuajó.")

    return tuple(
        tuple(
            tuple((float(longitude), float(latitude)) for longitude, latitude in ring)
            for ring in polygon
        )
        for polygon in coordinates
    )


def _point_on_segment(point: Position, start: Position, end: Position) -> bool:
    longitude, latitude = point
    start_longitude, start_latitude = start
    end_longitude, end_latitude = end
    cross_product = (latitude - start_latitude) * (
        end_longitude - start_longitude
    ) - (longitude - start_longitude) * (end_latitude - start_latitude)

    if abs(cross_product) > _BOUNDARY_TOLERANCE:
        return False

    return (
        min(start_longitude, end_longitude) - _BOUNDARY_TOLERANCE
        <= longitude
        <= max(start_longitude, end_longitude) + _BOUNDARY_TOLERANCE
        and min(start_latitude, end_latitude) - _BOUNDARY_TOLERANCE
        <= latitude
        <= max(start_latitude, end_latitude) + _BOUNDARY_TOLERANCE
    )


def _ring_relation(point: Position, ring: Ring) -> int:
    inside = False
    longitude, latitude = point

    for index, start in enumerate(ring):
        end = ring[(index + 1) % len(ring)]
        if _point_on_segment(point, start, end):
            return 0

        start_longitude, start_latitude = start
        end_longitude, end_latitude = end
        if (start_latitude > latitude) != (end_latitude > latitude):
            intersection_longitude = start_longitude + (
                (latitude - start_latitude)
                * (end_longitude - start_longitude)
                / (end_latitude - start_latitude)
            )
            if longitude < intersection_longitude:
                inside = not inside

    return 1 if inside else -1


def _polygon_covers_point(point: Position, polygon: Polygon) -> bool:
    exterior_relation = _ring_relation(point, polygon[0])
    if exterior_relation < 0:
        return False
    if exterior_relation == 0:
        return True

    for hole in polygon[1:]:
        hole_relation = _ring_relation(point, hole)
        if hole_relation == 0:
            return True
        if hole_relation > 0:
            return False

    return True


def is_within_pehuajo_boundary(latitude: float, longitude: float) -> bool:
    point = (float(longitude), float(latitude))
    return any(
        _polygon_covers_point(point, polygon)
        for polygon in _load_pehuajo_boundary()
    )
