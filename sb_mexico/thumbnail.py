"""Generate a dark-theme real-streets SVG city preview (thumbnail.svg) for Railyard."""

from __future__ import annotations

import gzip
import json
import math
import os
from pathlib import Path
from typing import Any, Iterable, Sequence

THUMBNAIL_WIDTH = 1920
THUMBNAIL_HEIGHT = 1080
DEFAULT_THUMBNAIL_ZOOM = 12.0

# Subway Builder dark-theme palette for city picker previews.
COLOR_LAND = "#0f141e"
COLOR_WATER = "#162b4d"
COLOR_RUNWAY_FILL = "#2c3a4f"
COLOR_RUNWAY_STROKE = "#4a5f7d"

ROAD_STYLES: tuple[tuple[str, str, float, float, float], ...] = (
    # (roadClass, stroke_color, stroke_width, opacity, min_step_px)
    ("minor", "#2b3648", 1.1, 0.85, 2.2),
    ("medium", "#4b5d78", 1.9, 0.90, 1.6),
    ("major", "#7c93b5", 2.8, 0.95, 1.2),
    ("highway", "#c8d6eb", 4.0, 1.00, 1.0),
)

_MAX_MERCATOR_LAT = 85.05112878


def _clamp_lat(lat: float) -> float:
    return max(-_MAX_MERCATOR_LAT, min(_MAX_MERCATOR_LAT, float(lat)))


def _lon_to_merc_x(lon: float) -> float:
    return (float(lon) + 180.0) / 360.0


def _lat_to_merc_y(lat: float) -> float:
    rad = math.radians(_clamp_lat(lat))
    return (1.0 - math.log(math.tan(rad) + 1.0 / math.cos(rad)) / math.pi) / 2.0


def _merc_x_to_lon(mx: float) -> float:
    return mx * 360.0 - 180.0


def _merc_y_to_lat(my: float) -> float:
    n = math.pi * (1.0 - 2.0 * my)
    return math.degrees(math.atan(math.sinh(n)))


def resolve_thumbnail_viewport(
    config_data: dict[str, Any],
    width: int = THUMBNAIL_WIDTH,
    height: int = THUMBNAIL_HEIGHT,
) -> dict[str, float] | None:
    """Resolve the Web Mercator viewport matching Railyard's framing conventions.

    Priority:
      1. ``thumbnailBbox`` ([west, south, east, north]) when explicitly set.
      2. ``initialViewState`` (longitude, latitude, zoom), matching Railyard's
         16:9 span calculation around the initial camera center.
      3. ``bbox`` ([west, south, east, north]) fallback.
    """
    aspect = float(width) / float(height)

    def _from_bbox(bbox: Sequence[Any]) -> dict[str, float] | None:
        if not isinstance(bbox, (list, tuple)) or len(bbox) < 4:
            return None
        try:
            west, south, east, north = (float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3]))
        except (TypeError, ValueError):
            return None
        if not all(math.isfinite(v) for v in (west, south, east, north)):
            return None
        if east <= west or north <= south:
            return None
        x0, x1 = _lon_to_merc_x(west), _lon_to_merc_x(east)
        y0, y1 = _lat_to_merc_y(north), _lat_to_merc_y(south)
        span_x = max(x1 - x0, 1e-6)
        span_y = max(y1 - y0, 1e-6)
        if span_x < span_y * aspect:
            cx = (x0 + x1) * 0.5
            span_x = span_y * aspect
            x0, x1 = cx - span_x * 0.5, cx + span_x * 0.5
        else:
            cy = (y0 + y1) * 0.5
            span_y = span_x / aspect
            y0, y1 = cy - span_y * 0.5, cy + span_y * 0.5
        return _build_viewport(x0, y0, x1, y1, width, height)

    thumb_bbox = config_data.get("thumbnailBbox")
    if thumb_bbox:
        vp = _from_bbox(thumb_bbox)
        if vp is not None:
            return vp

    ivs = config_data.get("initialViewState")
    if isinstance(ivs, dict):
        try:
            lat = float(ivs.get("latitude", 0.0) or 0.0)
            lon = float(ivs.get("longitude", 0.0) or 0.0)
            zoom = float(ivs.get("zoom", 0.0) or 0.0)
        except (TypeError, ValueError):
            lat = lon = zoom = 0.0
        if math.isfinite(lat) and math.isfinite(lon) and (lat != 0.0 or lon != 0.0):
            if not math.isfinite(zoom) or zoom <= 0.0:
                zoom = DEFAULT_THUMBNAIL_ZOOM
            # Match MapLibre GL's 512px-tile viewport framing so the preview
            # captures the full 16:9 initialViewState area (coastline, arterial
            # corridors, airports, and urban core).
            world_px = 512.0 * (2.0 ** zoom)
            span_x = max(float(width) / world_px, 1e-6)
            span_y = max(float(height) / world_px, 1e-6)
            cx = _lon_to_merc_x(lon)
            cy = _lat_to_merc_y(lat)
            return _build_viewport(
                cx - span_x * 0.5,
                cy - span_y * 0.5,
                cx + span_x * 0.5,
                cy + span_y * 0.5,
                width,
                height,
            )

    return _from_bbox(config_data.get("bbox") or [])


def _build_viewport(
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    width: int,
    height: int,
) -> dict[str, float]:
    span_x = max(x1 - x0, 1e-9)
    span_y = max(y1 - y0, 1e-9)
    pad_x = span_x * 0.03
    pad_y = span_y * 0.03
    return {
        "x0": x0,
        "y0": y0,
        "span_x": span_x,
        "span_y": span_y,
        "scale_x": float(width) / span_x,
        "scale_y": float(height) / span_y,
        "width": float(width),
        "height": float(height),
        "min_lon": _merc_x_to_lon(x0 - pad_x),
        "max_lon": _merc_x_to_lon(x1 + pad_x),
        "min_lat": _merc_y_to_lat(min(1.0, y1 + pad_y)),
        "max_lat": _merc_y_to_lat(max(0.0, y0 - pad_y)),
    }


def _project(lon: float, lat: float, vp: dict[str, float]) -> tuple[float, float]:
    px = (_lon_to_merc_x(lon) - vp["x0"]) * vp["scale_x"]
    py = (_lat_to_merc_y(lat) - vp["y0"]) * vp["scale_y"]
    return px, py


def _fmt_coord(val: float, decimals: int = 1) -> str:
    if decimals <= 0:
        return str(int(round(val)))
    rounded = round(val, decimals)
    if rounded == 0.0:
        return "0"
    if abs(rounded - round(rounded)) < 1e-9:
        return str(int(round(rounded)))
    return f"{rounded:.{decimals}f}"


def _encode_linestring(
    coords: Sequence[Sequence[float]],
    vp: dict[str, float],
    min_step_px: float,
    decimals: int = 1,
) -> str | None:
    if len(coords) < 2:
        return None
    min_lon = vp["min_lon"]
    max_lon = vp["max_lon"]
    min_lat = vp["min_lat"]
    max_lat = vp["max_lat"]

    # Fast bounding-box rejection before projecting.
    in_view = False
    for pt in coords:
        if len(pt) < 2:
            continue
        lon, lat = pt[0], pt[1]
        if min_lon <= lon <= max_lon and min_lat <= lat <= max_lat:
            in_view = True
            break
    if not in_view:
        # Still allow long segments crossing across the viewport.
        lons = [pt[0] for pt in coords if len(pt) >= 2]
        lats = [pt[1] for pt in coords if len(pt) >= 2]
        if not lons or max(lons) < min_lon or min(lons) > max_lon or max(lats) < min_lat or min(lats) > max_lat:
            return None

    min_step_sq = min_step_px * min_step_px
    projected: list[tuple[float, float]] = []
    last_x = 0.0
    last_y = 0.0
    for idx, pt in enumerate(coords):
        if len(pt) < 2:
            continue
        px, py = _project(pt[0], pt[1], vp)
        if not projected:
            projected.append((px, py))
            last_x, last_y = px, py
        else:
            dx = px - last_x
            dy = py - last_y
            is_last = idx == len(coords) - 1
            if (dx * dx + dy * dy) >= min_step_sq or is_last:
                if dx != 0.0 or dy != 0.0:
                    projected.append((px, py))
                    last_x, last_y = px, py

    if len(projected) < 2:
        return None
    # Skip tiny sub-pixel minor road stubs.
    if len(projected) == 2:
        dx = projected[1][0] - projected[0][0]
        dy = projected[1][1] - projected[0][1]
        if (dx * dx + dy * dy) < (min_step_sq * 0.5):
            return None

    parts = [f"M{_fmt_coord(projected[0][0], decimals)} {_fmt_coord(projected[0][1], decimals)}"]
    for px, py in projected[1:]:
        parts.append(f"L{_fmt_coord(px, decimals)} {_fmt_coord(py, decimals)}")
    return "".join(parts)


def _encode_ring(
    ring: Sequence[Sequence[float]],
    vp: dict[str, float],
    min_step_px: float = 1.5,
    decimals: int = 1,
) -> str | None:
    if len(ring) < 3:
        return None
    min_step_sq = min_step_px * min_step_px
    projected: list[tuple[float, float]] = []
    last_x = 0.0
    last_y = 0.0
    for pt in ring:
        if len(pt) < 2:
            continue
        px, py = _project(pt[0], pt[1], vp)
        if not projected:
            projected.append((px, py))
            last_x, last_y = px, py
        else:
            dx = px - last_x
            dy = py - last_y
            if (dx * dx + dy * dy) >= min_step_sq:
                projected.append((px, py))
                last_x, last_y = px, py
    if len(projected) < 3:
        return None
    parts = [f"M{_fmt_coord(projected[0][0], decimals)} {_fmt_coord(projected[0][1], decimals)}"]
    for px, py in projected[1:]:
        parts.append(f"L{_fmt_coord(px, decimals)} {_fmt_coord(py, decimals)}")
    parts.append("Z")
    return "".join(parts)


def _encode_screen_ring(
    coords: Sequence[tuple[float, float]],
    decimals: int = 1,
) -> str | None:
    if len(coords) < 3:
        return None
    parts = [f"M{_fmt_coord(coords[0][0], decimals)} {_fmt_coord(coords[0][1], decimals)}"]
    for px, py in coords[1:]:
        parts.append(f"L{_fmt_coord(px, decimals)} {_fmt_coord(py, decimals)}")
    parts.append("Z")
    return "".join(parts)


def _collect_water_paths(ocean_path: Path, vp: dict[str, float]) -> list[str]:
    if not ocean_path.is_file():
        return []
    try:
        if ocean_path.suffix == ".gz":
            with gzip.open(ocean_path, "rt", encoding="utf-8") as stream:
                ocean_data = json.load(stream)
        else:
            ocean_data = json.loads(ocean_path.read_text(encoding="utf-8"))
    except Exception:
        return []

    depths = ocean_data.get("depths")
    if not isinstance(depths, list) or not depths:
        return []

    min_lon = vp["min_lon"]
    max_lon = vp["max_lon"]
    min_lat = vp["min_lat"]
    max_lat = vp["max_lat"]

    visible_polys: list[list[list[Sequence[float]]]] = []
    for entry in depths:
        if not isinstance(entry, dict):
            continue
        b = entry.get("b")
        if isinstance(b, list) and len(b) >= 4:
            if b[2] < min_lon or b[0] > max_lon or b[3] < min_lat or b[1] > max_lat:
                continue
        rings = entry.get("p")
        if isinstance(rings, list) and rings:
            visible_polys.append(rings)

    if not visible_polys:
        return []

    # Union water grid cells in screen space when Shapely is available so internal
    # grid-cell boundaries disappear and the resulting SVG path stays tiny.
    try:
        from shapely.geometry import Polygon as ShapelyPolygon, box as shapely_box
        from shapely.ops import unary_union

        clip_box = shapely_box(-40.0, -40.0, vp["width"] + 40.0, vp["height"] + 40.0)
        geoms = []
        for rings in visible_polys:
            outer = [_project(pt[0], pt[1], vp) for pt in rings[0] if len(pt) >= 2]
            if len(outer) < 3:
                continue
            holes = [
                [_project(pt[0], pt[1], vp) for pt in hole if len(pt) >= 2]
                for hole in rings[1:]
            ]
            holes = [h for h in holes if len(h) >= 3]
            poly = ShapelyPolygon(outer, holes)
            if not poly.is_valid:
                poly = poly.buffer(0)
            if not poly.is_empty:
                geoms.append(poly)

        if not geoms:
            return []

        merged = unary_union(geoms)
        merged = merged.intersection(clip_box).simplify(2.0, preserve_topology=True)
        paths: list[str] = []

        def _extract_poly_paths(geom: Any) -> None:
            if geom.is_empty:
                return
            gtype = geom.geom_type
            if gtype == "Polygon":
                ring_d = _encode_screen_ring(list(geom.exterior.coords)[:-1], decimals=1)
                if ring_d:
                    ring_parts = [ring_d]
                    for interior in geom.interiors:
                        hole_d = _encode_screen_ring(list(interior.coords)[:-1], decimals=1)
                        if hole_d:
                            ring_parts.append(hole_d)
                    paths.append(" ".join(ring_parts))
            elif gtype in ("MultiPolygon", "GeometryCollection"):
                for part in geom.geoms:
                    _extract_poly_paths(part)

        _extract_poly_paths(merged)
        return paths
    except Exception:
        paths = []
        for rings in visible_polys:
            ring_parts = []
            for ring in rings:
                d = _encode_ring(ring, vp, min_step_px=2.0, decimals=1)
                if d:
                    ring_parts.append(d)
            if ring_parts:
                paths.append(" ".join(ring_parts))
        return paths


def _collect_runway_paths(runways_path: Path, vp: dict[str, float]) -> list[str]:
    if not runways_path.is_file():
        return []
    try:
        data = json.loads(runways_path.read_text(encoding="utf-8"))
    except Exception:
        return []

    min_lon = vp["min_lon"]
    max_lon = vp["max_lon"]
    min_lat = vp["min_lat"]
    max_lat = vp["max_lat"]

    paths: list[str] = []
    for feat in data.get("features", []):
        geom = feat.get("geometry") or {}
        gtype = geom.get("type")
        coords = geom.get("coordinates")
        if not coords:
            continue
        polygons = [coords] if gtype == "Polygon" else (coords if gtype == "MultiPolygon" else [])
        for poly in polygons:
            if not poly or not poly[0]:
                continue
            outer = poly[0]
            lons = [pt[0] for pt in outer if len(pt) >= 2]
            lats = [pt[1] for pt in outer if len(pt) >= 2]
            if not lons or max(lons) < min_lon or min(lons) > max_lon or max(lats) < min_lat or min(lats) > max_lat:
                continue
            ring_parts = []
            for ring in poly:
                d = _encode_ring(ring, vp, min_step_px=1.0, decimals=1)
                if d:
                    ring_parts.append(d)
            if ring_parts:
                paths.append(" ".join(ring_parts))
    return paths


def _collect_road_paths(roads_path: Path, vp: dict[str, float]) -> dict[str, list[str]]:
    buckets: dict[str, list[str]] = {cls: [] for cls, *_ in ROAD_STYLES}
    if not roads_path.is_file():
        return buckets
    try:
        data = json.loads(roads_path.read_text(encoding="utf-8"))
    except Exception:
        return buckets

    step_by_class = {cls: step for cls, _, _, _, step in ROAD_STYLES}
    decimals_by_class = {"minor": 0, "medium": 1, "major": 1, "highway": 1}

    for feat in data.get("features", []):
        geom = feat.get("geometry") or {}
        gtype = geom.get("type")
        coords = geom.get("coordinates")
        if not coords:
            continue
        props = feat.get("properties") or {}
        raw_class = str(props.get("roadClass") or "minor").lower()
        road_class = raw_class if raw_class in buckets else "minor"
        min_step = step_by_class[road_class]
        decimals = decimals_by_class[road_class]

        lines: Iterable[Sequence[Sequence[float]]]
        if gtype == "LineString":
            lines = (coords,)
        elif gtype == "MultiLineString":
            lines = coords
        else:
            continue

        bucket = buckets[road_class]
        for line in lines:
            encoded = _encode_linestring(line, vp, min_step_px=min_step, decimals=decimals)
            if encoded:
                bucket.append(encoded)

    return buckets


def render_thumbnail_svg(
    config_data: dict[str, Any],
    roads_path: str | os.PathLike[str] | None = None,
    runways_path: str | os.PathLike[str] | None = None,
    ocean_path: str | os.PathLike[str] | None = None,
    width: int = THUMBNAIL_WIDTH,
    height: int = THUMBNAIL_HEIGHT,
) -> str:
    """Render a 16:9 dark-theme SVG city preview string."""
    vp = resolve_thumbnail_viewport(config_data, width=width, height=height)

    lines = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}">',
        f'  <rect width="{width}" height="{height}" fill="{COLOR_LAND}"/>',
    ]

    if vp is not None:
        if ocean_path is not None:
            water_paths = _collect_water_paths(Path(ocean_path), vp)
            if water_paths:
                lines.append(
                    f'  <path d="{" ".join(water_paths)}" fill="{COLOR_WATER}" '
                    f'fill-rule="evenodd" stroke="none"/>'
                )

        if runways_path is not None:
            runway_paths = _collect_runway_paths(Path(runways_path), vp)
            if runway_paths:
                lines.append(
                    f'  <path d="{" ".join(runway_paths)}" fill="{COLOR_RUNWAY_FILL}" '
                    f'fill-rule="evenodd" stroke="{COLOR_RUNWAY_STROKE}" stroke-width="1.2"/>'
                )

        if roads_path is not None:
            road_buckets = _collect_road_paths(Path(roads_path), vp)
            for road_class, color, stroke_width, opacity, _ in ROAD_STYLES:
                segments = road_buckets.get(road_class)
                if not segments:
                    continue
                opacity_attr = f' stroke-opacity="{opacity:g}"' if opacity < 1.0 else ""
                lines.append(
                    f'  <path d="{"".join(segments)}" fill="none" stroke="{color}" '
                    f'stroke-width="{stroke_width:g}" stroke-linecap="round" '
                    f'stroke-linejoin="round"{opacity_attr}/>'
                )

    lines.append("</svg>")
    return "\n".join(lines) + "\n"


def generate_city_thumbnail(
    out_dir: str | os.PathLike[str],
    config_data: dict[str, Any] | None = None,
    output_filename: str = "thumbnail.svg",
) -> Path:
    """Generate and write ``thumbnail.svg`` inside ``out_dir`` from built map assets."""
    out_path = Path(out_dir)
    if config_data is None:
        cfg_file = out_path / "config.json"
        if cfg_file.is_file():
            config_data = json.loads(cfg_file.read_text(encoding="utf-8"))
        else:
            config_data = {}

    roads_path = out_path / "roads.geojson"
    runways_path = out_path / "runways_taxiways.geojson"
    ocean_path = out_path / "ocean_depth_index.json.gz"

    svg_text = render_thumbnail_svg(
        config_data=config_data,
        roads_path=roads_path if roads_path.is_file() else None,
        runways_path=runways_path if runways_path.is_file() else None,
        ocean_path=ocean_path if ocean_path.is_file() else None,
    )

    target = out_path / output_filename
    target.write_text(svg_text, encoding="utf-8", newline="\n")
    return target
