"""
sb_mexico.pipeline
==================
Orquestador principal del proceso de generación de mapas y demanda.
Integra las fuentes del INEGI, el modelo gravitatorio y la exportación/empaquetado
con validaciones automáticas de integridad.
"""

import os
import glob
import json
import warnings
import zipfile
import yaml
import numpy as np
import geopandas as gpd
from typing import Dict, Any, Optional, List

from rich.console import Console
from rich.table import Table
from rich.panel import Panel

from sb_mexico.inegi import (
    load_denue,
    load_cpv_demography,
    calibrate_denue_employment,
    parse_enoe_indicators,
    parse_ce2024_municipal,
    parse_conapo_projections
)
from sb_mexico.gravity import (
    build_demand_grid,
    simulate_gravity_demand,
    sanitize_demand_points,
    assign_zones,
    build_arterial_road_network,
    ArterialRoadIndex,
    merge_identical_commutes,
    consolidate_small_pops,
    cluster_demand_points,
    sync_demand_points_and_pops,
    apply_modal_competitiveness_experiment,
    calculate_commute_distance_distribution,
    recommend_gravity_beta,
    sanitize_max_distance_km
)
from sb_mexico.osrm import (
    is_docker_available,
    prepare_osrm_network_wsl,
    start_osrm_daemon_wsl,
    stop_osrm_daemon_wsl,
    enrich_pops_with_osrm,
    calculate_canonical_driving_fallback
)
from sb_mexico.cartography import build_city_map
from sb_mexico.special_demand import (
    generate_special_demand_points_doc,
    validate_special_demand_points,
    save_special_demand_points
)
from sb_mexico.residential import validate_placement_mode, discover_marco_layers, grid_accounting
from sb_mexico.residential_employment import validate_employment_mode, attach_source_context
from sb_mexico.workplace_employment import validate_workplace_mode, load_workplaces
from sb_mexico.inegi import resolve_projection_year

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
console = Console()


def _dedup_glob(patterns: List[str]) -> List[str]:
    """Expande y desduplica rutas de archivos existentes."""
    seen = set()
    result = []
    for pat in patterns:
        for f in glob.glob(pat):
            abs_f = os.path.abspath(f)
            if abs_f not in seen and os.path.isfile(abs_f):
                seen.add(abs_f)
                result.append(abs_f)
    return result


def compute_effective_min_zoom(city_info: Dict[str, Any], bbox_list: List[float]) -> int:
    """Calcula o valida el minZoom para config.json (estrictamente entero [9, 12] para Go/Railyard y MapLibre)."""
    raw = city_info.get("min_zoom")
    if raw is not None and str(raw).strip().lower() not in ("", "auto", "none"):
        try:
            val = int(round(float(raw)))
            if val < 9:
                return 9
            if val > 12:
                return 12
            return val
        except (ValueError, TypeError):
            pass

    import math

    span_ref = None
    # 1. Prioridad: Núcleo Urbano (Zonificación Concéntrica - Regla 13)
    core = city_info.get("urban_core_polygon")
    if core:
        coords = []
        if isinstance(core, dict):
            if core.get("type") == "FeatureCollection":
                for f in core.get("features", []):
                    geom = f.get("geometry", {})
                    if geom.get("type") == "Polygon":
                        coords.extend(geom.get("coordinates", [[]])[0])
            elif core.get("type") == "Feature":
                geom = core.get("geometry", {})
                if geom.get("type") == "Polygon":
                    coords.extend(geom.get("coordinates", [[]])[0])
            elif core.get("type") == "Polygon":
                coords.extend(core.get("coordinates", [[]])[0])
        elif isinstance(core, (list, tuple)):
            for pt in core:
                if isinstance(pt, (list, tuple)) and len(pt) >= 2:
                    coords.append(pt)
        if len(coords) >= 3:
            lons = [float(pt[0]) for pt in coords]
            lats = [float(pt[1]) for pt in coords]
            c_span = max(max(lons) - min(lons), max(lats) - min(lats))
            if c_span >= 0.05:
                span_ref = c_span

    # 2. Si no hay núcleo urbano válido, usar el BBOX metropolitano
    if span_ref is None and bbox_list and len(bbox_list) >= 4:
        d_lon = abs(float(bbox_list[2]) - float(bbox_list[0]))
        d_lat = abs(float(bbox_list[3]) - float(bbox_list[1]))
        span_ref = max(d_lon, d_lat, 0.05)

    if span_ref is not None:
        # Fórmula calibrada MapLibre/WebGL (1920px ancho, 512px tesela, margen de resguardo)
        suggested = math.log2(900.0 / span_ref)
        clamped = max(9.0, min(12.0, suggested))
        return int(round(clamped))

    return 10


def load_city_config(config_path: str) -> Dict[str, Any]:
    """Carga y valida el archivo YAML de configuración de la ciudad."""
    resolved = config_path
    if not os.path.isabs(resolved):
        candidates = [
            os.path.abspath(resolved),
            os.path.abspath(os.path.join(ROOT_DIR, resolved)),
            os.path.abspath(os.path.join(ROOT_DIR, "cities", os.path.basename(resolved)))
        ]
        for c in candidates:
            if os.path.exists(c):
                resolved = c
                break

    if not os.path.exists(resolved):
        raise FileNotFoundError(f"No se encontró el archivo de configuración en '{config_path}' (buscado en: '{resolved}')")

    with open(resolved, "r", encoding="utf-8") as f:
        config = yaml.safe_load(f)

    from sb_mexico.special_demand import require_resolved_poi_demand
    require_resolved_poi_demand(config.get("pois"))

    # Validaciones mínimas requeridas
    required_keys = ["city", "macroeconomics"]
    for k in required_keys:
        if k not in config:
            raise KeyError(f"El archivo de configuración carece de la sección obligatoria '{k}'.")

    # Normalizar BBOX para prevenir coordenadas invertidas
    if "city" in config and "bbox" in config["city"]:
        raw_b = config["city"]["bbox"]
        if isinstance(raw_b, (list, tuple)) and len(raw_b) == 4:
            try:
                config["city"]["bbox"] = [
                    round(min(float(raw_b[0]), float(raw_b[2])), 4),
                    round(min(float(raw_b[1]), float(raw_b[3])), 4),
                    round(max(float(raw_b[0]), float(raw_b[2])), 4),
                    round(max(float(raw_b[1]), float(raw_b[3])), 4)
                ]
            except (ValueError, TypeError):
                pass

    from sb_mexico.config_defaults import apply_demand_defaults
    apply_demand_defaults(config)
    from sb_mexico.demand_v2.request import validate_config
    validate_config(config)
    validate_placement_mode(config['city']['residential_placement'])
    validate_employment_mode(config['macroeconomics'].get('residential_employment', 'legacy'))
    from sb_mexico.demographic_reference import validate_reference
    if config.get('demand', {}).get('engine') != 'v2':
        validate_reference(config['macroeconomics'])
    validate_workplace_mode(config['macroeconomics'].get('workplace_employment', 'legacy'))
    if config['macroeconomics'].get('workplace_employment') == 'historical_transfer':
        from sb_mexico.historical_transfer import validate_transfer_contract
        validate_transfer_contract(config['macroeconomics'].get('historical_workplace_transfer'))
    return config


def validate_exported_commutes(pops, demand_points, expected_commuters):
    """Reject self-commutes, missing endpoints or lost mass before export.

    Preserve the existing display policy for an unserved special POI: its
    declared jobs may remain visible even when no commuters were allocated.
    """
    from collections import Counter
    points = {point['id']: point for point in demand_points}
    incoming, outgoing = Counter(), Counter()
    errors = []
    if len(points) != len(demand_points):
        errors.append('Duplicate demand point IDs')
    for pop in pops:
        residence, job, size = pop['residenceId'], pop['jobId'], pop['size']
        if size <= 0:
            errors.append(f"{pop.get('id', '?')}: nonpositive size={size}")
        if residence == job and size > 0:
            errors.append(f"{pop.get('id', '?')}: self-commute {residence}->{job}, size={size}")
        if residence not in points or job not in points:
            errors.append(f"{pop.get('id', '?')}: missing endpoint {residence}->{job}")
        outgoing[residence] += size
        incoming[job] += size
    actual = sum(pop['size'] for pop in pops)
    if actual != expected_commuters:
        errors.append(f'Commuter budget: exported={actual}, expected={expected_commuters}')
    for point in demand_points:
        key = point['id']
        if point.get('residents', 0) != outgoing[key]:
            errors.append(f'{key}: displayed residents differ from realized commuters')
        unserved_special = point.get('is_special', False) and incoming[key] == 0
        if not unserved_special and point.get('jobs', 0) != incoming[key]:
            errors.append(f'{key}: displayed jobs differ from realized commuters')
    if errors:
        raise ValueError('Commute export integrity failed: ' + '; '.join(errors[:10]) +
                         (f'; {len(errors)-10} further errors' if len(errors) > 10 else ''))


def validate_cohort_spatial_integrity(
    pops: List[Dict[str, Any]],
    demand_points: List[Dict[str, Any]]
) -> None:
    """
    Auditoría estricta pre-exportación para garantizar que ninguna cohorte (pop)
    contenga distancias físicamente imposibles, micro-atajos anómalos o tiempos no válidos.
    Lanza ValueError y aborta el pipeline si se detecta cualquier anomalía.
    """
    import math
    dp_locs = {p["id"]: p["location"] for p in demand_points if "id" in p and "location" in p}
    anomalies = []

    for p in pops:
        pid = p.get("id", "unknown")
        r_id = p.get("residenceId")
        j_id = p.get("jobId")
        d_road = p.get("drivingDistance", 0)
        d_sec = p.get("drivingSeconds", 0)

        if d_sec <= 0:
            anomalies.append(f"{pid}: drivingSeconds={d_sec} <= 0")
            continue

        o_loc = dp_locs.get(r_id)
        d_loc = dp_locs.get(j_id)
        if not o_loc or not d_loc:
            continue

        if r_id == j_id:
            continue

        cos_lat = math.cos(math.radians((o_loc[1] + d_loc[1]) / 2.0))
        dx_m = (d_loc[0] - o_loc[0]) * 111_320.0 * cos_lat
        dy_m = (d_loc[1] - o_loc[1]) * 110_574.0
        euclid_m = math.hypot(dx_m, dy_m)

        # Regla 1: Distancia euclidiana > 500m pero drivingDistance < 70% euclidiana
        if euclid_m > 500.0 and d_road < (0.70 * euclid_m):
            anomalies.append(
                f"{pid}: {r_id}->{j_id} Euclid={euclid_m:.0f}m but drivingDistance={d_road}m (< 0.70x)"
            )

        # Regla 2: Puntos distintos (> 250m euclidiano) pero drivingDistance < 150m
        elif euclid_m > 250.0 and d_road < 150:
            anomalies.append(
                f"{pid}: {r_id}->{j_id} Euclid={euclid_m:.0f}m but drivingDistance={d_road}m (< 150m)"
            )

    if anomalies:
        err_msg = (
            f"Fallo de integridad espacial: Se detectaron {len(anomalies)} cohortes con distancias "
            f"físicamente imposibles antes de exportar demand_data.json:\n"
            + "\n".join(f"  - {a}" for a in anomalies[:10])
        )
        if len(anomalies) > 10:
            err_msg += f"\n  ... y {len(anomalies) - 10} más."
        raise ValueError(err_msg)


def execute_pipeline(
    config_path: str,
    skip_map: bool = False,
    output_dir: str = ".",
    data_dir: Optional[str] = None,
    include_driving_path: Optional[bool] = None,
    labels_only: bool = False,
    skip_demand: bool = False,
    skip_packaging: bool = False
) -> str:
    """
    Ejecuta el pipeline completo de principio a fin de manera determinista y autovalidada.
    """
    console.print(Panel.fit("[bold green]SUBWAY BUILDER MÉXICO v7.2[/bold green]\n[cyan]Pipeline Integral y Autovalidado[/cyan]"))

    cfg = load_city_config(config_path)
    city_info = cfg["city"]
    macro = cfg["macroeconomics"]
    routing_cfg = cfg.get("routing", {})

    if include_driving_path is None:
        if "include_driving_path" in routing_cfg:
            include_driving_path = bool(routing_cfg["include_driving_path"])
        elif "include_driving_path" in macro:
            include_driving_path = bool(macro["include_driving_path"])
        else:
            include_driving_path = bool(cfg.get("include_driving_path", False))

    pois_cfg = cfg.get("pois") or []
    poi_ids = [p.get("id") for p in pois_cfg if isinstance(p, dict) and "id" in p]
    from collections import Counter
    poi_counts = Counter(poi_ids)
    dup_ids = [pid for pid, count in poi_counts.items() if count > 1]
    if dup_ids:
        raise ValueError(
            f"Error de integridad en configuración de POIs: Se detectaron IDs duplicados: {dup_ids}. "
            "Cada POI debe tener un ID único para evitar colisiones y pérdida de nodos en Subway Builder."
        )

    city_code = city_info["code"]
    city_base = os.path.splitext(os.path.basename(config_path))[0].lower()
    bbox_list = city_info["bbox"]  # [min_lon, min_lat, max_lon, max_lat]
    bbox_dict = {
        "min_lon": bbox_list[0],
        "min_lat": bbox_list[1],
        "max_lon": bbox_list[2],
        "max_lat": bbox_list[3]
    }

    # Garantizar salida aislada en dist/<ciudad> si no se especifica una ruta dedicada
    if output_dir in (".", ROOT_DIR, ""):
        out_dir = os.path.join(ROOT_DIR, "dist", city_base)
    else:
        out_dir = os.path.abspath(output_dir)
    os.makedirs(out_dir, exist_ok=True)

    # Resolución estrictamente aislada de fuentes de datos por proyecto
    search_dirs = []

    # 1. Carpeta específica del proyecto
    project_dir = None
    if data_dir:
        project_dir = os.path.abspath(data_dir)
    elif cfg.get("data_dir"):
        c_dir = cfg.get("data_dir")
        project_dir = c_dir if os.path.isabs(c_dir) else os.path.join(ROOT_DIR, c_dir)
    else:
        cand_base = os.path.join(ROOT_DIR, "data", city_base)
        cand_code = os.path.join(ROOT_DIR, "data", city_code.lower())
        if os.path.exists(cand_base):
            project_dir = cand_base
        elif os.path.exists(cand_code):
            project_dir = cand_code

    if project_dir and os.path.exists(project_dir):
        search_dirs.append(project_dir)

    # 2. Raíz de data/ reservada exclusivamente para datasets nacionales (OSM PBF y CONAPO)
    national_data_dir = os.path.join(ROOT_DIR, "data")
    if os.path.exists(national_data_dir) and national_data_dir not in search_dirs:
        search_dirs.append(national_data_dir)

    def find_sources(patterns: List[str]) -> List[str]:
        candidates = []
        for sdir in search_dirs:
            for pat in patterns:
                candidates.append(os.path.join(sdir, pat))
        return _dedup_glob(candidates)

    src_dir = search_dirs[0] if search_dirs else ROOT_DIR
    if not skip_demand:
        if cfg.get('demand', {}).get('engine') != 'v2':
            if macro.get('workplace_employment') == 'auto':
                from sb_mexico.demand_sources import select_sources
                from sb_mexico.automatic_workplace import resolve_automatic_workplace
                # Fail conflicting source controls before expensive cartography.
                resolve_automatic_workplace(
                    select_sources(project_dir or national_data_dir, national_data_dir, 'denue', cfg.get('data_exclusions', [])),
                    select_sources(project_dir or national_data_dir, national_data_dir, 'ce', cfg.get('data_exclusions', [])),
                    macro, ROOT_DIR)
            if macro.get('workplace_employment') == 'historical_transfer':
                from sb_mexico.demand_sources import select_sources
                from sb_mexico.historical_transfer import checked_sources
                checked_sources(select_sources(project_dir or national_data_dir, national_data_dir,
                                               'denue', cfg.get('data_exclusions', [])), macro, ROOT_DIR)
        elif macro.get('workplace_employment') == 'auto':
            # Fast preflight check for v2: verify CE activity years without loading DENUE CSVs
            from sb_mexico.demand_sources import select_sources
            from sb_mexico.ce_controls import read_saic_controls
            ce_sources = select_sources(project_dir or national_data_dir, national_data_dir, 'ce', cfg.get('data_exclusions', []))
            if ce_sources:
                controls = read_saic_controls(ce_sources)
                years = {r['reference_year'] for r in controls.values() if r.get('reference_year') is not None}
                if len(years) > 1:
                    raise ValueError('Automatic CE transfer found multiple activity years; select one year of CE sources')

    # =========================================================================
    # 1. COMPILACIÓN CARTOGRÁFICA (SI NO SE OMITE)
    # =========================================================================
    if not skip_map:
        console.print(f"\n[bold yellow]1. Compilación Cartográfica ({city_code})[/bold yellow]")
        pbf_candidates = find_sources(["*.osm.pbf"])
        osm_pbf = pbf_candidates[0] if pbf_candidates else None
        build_city_map(
            city_code=city_code,
            bbox=bbox_list,
            osm_pbf_path=osm_pbf,
            building_filter_size=city_info.get("building_filter_size", 15.0),
            building_simplification=city_info.get("building_simplification", 0.2),
            include_ocean=city_info.get("include_ocean", False),
            urban_parks_only=city_info.get("urban_parks_only", False),
            urban_core_polygon=city_info.get("urban_core_polygon"),
            lod_peripheral_roads=city_info.get("lod_peripheral_roads", "standard"),
            include_pedestrian_paths=city_info.get("include_pedestrian_paths", False),
            lod_peripheral_labels=city_info.get("lod_peripheral_labels", "none"),
            lod_peripheral_buildings=city_info.get("lod_peripheral_buildings", "none"),
            places=cfg.get("places", []),
            deleted_places=cfg.get("deleted_places", []),
            toponymy_mode=cfg.get("toponymy_mode", "replace"),
            toponymy_pipeline=cfg.get("toponymy"),
            create_building_foundations=city_info.get("create_building_foundations", True),
            max_building_tile_size=city_info.get("max_building_tile_size"),
            color_military_like_aerodrome=city_info.get("color_military_like_aerodrome", True),
            places_suffix=city_info.get("places_suffix", ""),
            labels_only=labels_only,
            output_dir=out_dir
        )
    else:
        console.print(f"\n[dim]1. Compilación Cartográfica omitida por parámetro.[/dim]")

    if skip_demand:
        console.print(f"\n[bold green]2. Reutilizando Demanda Existente (skip_demand=True)[/bold green]")
        demand_candidates = [
            os.path.join(out_dir, "demand_data.json"),
            os.path.join(src_dir, "demand_data.json"),
        ]
        existing_demand = next((c for c in demand_candidates if os.path.exists(c)), None)
        if not existing_demand:
            if not skip_map:
                map_file = os.path.join(out_dir, f"{city_code}.pmtiles")
                console.print(f"[cyan]-> Cartografía compilada con éxito. No se encontró demand_data.json previo (modo Solo Mapa sin demanda).[/cyan]")
                return map_file
            raise RuntimeError(f"No se encontró demand_data.json en '{out_dir}' ni '{src_dir}' para reutilizar demanda.")

        if existing_demand != os.path.join(out_dir, "demand_data.json"):
            shutil.copy2(existing_demand, os.path.join(out_dir, "demand_data.json"))

        demand_out_path = os.path.join(out_dir, "demand_data.json")
        with open(demand_out_path, "r", encoding="utf-8") as f:
            demand_payload = json.load(f)

        points = demand_payload.get("points", [])
        pops = demand_payload.get("pops", [])
        total_viajeros = sum(p.get("size", 0) for p in pops)

        manual_center = city_info.get("initial_center")
        if manual_center and isinstance(manual_center, (list, tuple)) and len(manual_center) == 2:
            center_lon = float(manual_center[0])
            center_lat = float(manual_center[1])
        else:
            total_mass = sum(p.get("residents", 0) + 1.5 * p.get("jobs", 0) for p in points)
            if total_mass > 0:
                center_lon = sum(p["location"][0] * (p.get("residents", 0) + 1.5 * p.get("jobs", 0)) for p in points) / total_mass
                center_lat = sum(p["location"][1] * (p.get("residents", 0) + 1.5 * p.get("jobs", 0)) for p in points) / total_mass
            else:
                center_lon = (bbox_dict["min_lon"] + bbox_dict["max_lon"]) / 2.0
                center_lat = (bbox_dict["min_lat"] + bbox_dict["max_lat"]) / 2.0

        cfg_out_path = os.path.join(out_dir, "config.json")
        config_data = {
            "name": city_info.get("name", city_code),
            "code": city_code,
            "description": city_info.get("description", f"Mapa de {city_info.get('name', city_code)}"),
            "bbox": [float(x) for x in bbox_list[:4]],
            "country": str(city_info.get("country", "MX") or "MX").upper()[:2],
            "population": int(total_viajeros),
            "minZoom": compute_effective_min_zoom(city_info, bbox_list),
            "initialViewState": {
                "zoom": float(city_info.get("initial_zoom", 12.0)),
                "latitude": round(float(center_lat), 5),
                "longitude": round(float(center_lon), 5),
                "pitch": 0,
                "bearing": 0
            },
            "creator": city_info.get("creator", "Subway Builder México v7.2"),
            "version": "7.2.0"
        }
        with open(cfg_out_path, "w", encoding="utf-8") as f:
            json.dump(config_data, f, indent=2, ensure_ascii=False)

        sp_doc = None
        if pois_cfg:
            sp_doc = generate_special_demand_points_doc(
                map_code=city_code,
                special_pois_cfg=pois_cfg,
                demand_points=points
            )
            save_special_demand_points(sp_doc, os.path.join(out_dir, "special_demand_points.json"))
            from sb_mexico.special_demand import write_railyard_metadata_dir
            write_railyard_metadata_dir(out_dir, sp_doc)

        from sb_mexico.special_demand import generate_railyard_description_md
        city_summary_info = {
            **city_info,
            "code": city_code,
            "bbox": bbox_list,
            "version": "7.2.0"
        }
        generate_railyard_description_md(
            city_info=city_summary_info,
            demand_payload=demand_payload,
            special_demand_points_doc=sp_doc,
            out_dir=out_dir
        )
        if skip_packaging:
            return demand_out_path
        return package_demand_outputs(out_dir, city_code, demand_out_path, points, pops, total_viajeros)

    # =========================================================================
    # 2. INGESTA ESTADÍSTICA DE LA CUATRIFECTA INEGI
    # =========================================================================
    if cfg.get('demand', {}).get('engine') == 'v2':
        from sb_mexico.demand_v2.integration import execute_candidate
        return execute_candidate(cfg, ROOT_DIR, project_dir, out_dir, include_driving_path, skip_packaging=skip_packaging)

    from sb_mexico.config_defaults import validate_routing_config
    speed_mult = validate_routing_config(cfg)
    if abs(speed_mult - 1.0) > 1e-9:
        raise ValueError(
            "routing.driving_speed_multiplier solo es compatible con demand.engine='v2'; "
            "migra tu configuración a v2 o restablece driving_speed_multiplier a 1.0."
        )
    warnings.warn(
        "demand.engine='legacy' está deprecado y será eliminado en una versión futura; migra a demand.engine='v2'.",
        DeprecationWarning,
        stacklevel=2,
    )
    console.print(Panel(
        "[bold yellow]ADVERTENCIA DE DEPRECACIÓN:[/bold yellow] El motor de demanda [bold]legacy[/bold] está deprecado "
        "y será eliminado en una versión futura.\nActualiza tu configuración a [cyan]demand: {engine: \"v2\"}[/cyan] "
        "o configura tu proyecto desde el Wizard.",
        border_style="yellow",
    ))

    console.print(f"\n[bold yellow]2. Ingesta y Calibración INEGI[/bold yellow]")

    # Detección universal automática en todas las ubicaciones candidatas
    denue_files = find_sources(["*denue*.csv", "*DENUE*.csv"])
    cpv_files = find_sources([
        "*RESAGEBURB*.csv",
        "*resageburb*.csv",
        "*censo*.csv",
        "*censo*.xlsx",
        "*cpv*.csv"
    ])
    ce_files = find_sources([
        "*SAIC*.csv",
        "*saic*.csv",
        "*exporta*.csv",
        "*cenu24*.csv",
        "*tr_ce*.csv",
        "*ce_*.csv",
        "*ce2024*.csv"
    ])
    enoe_files = find_sources([
        "*2026_trim*.csv",
        "*2024_trim*.csv",
        "*2025_trim*.csv",
        "*trim*.csv",
        "*enoe*.csv"
    ])
    conapo_files = find_sources([
        "*pobproy*.csv",
        "*quinq*.csv",
        "*pob_proy*.csv",
        "*conapo*.csv",
        "data-*.csv",
        "*proyeccion*.csv"
    ])
    marco_files = find_sources([
        "*mza*.shp", "*mza*.geojson", "*mza*.gpkg",
        "*ageb*.shp", "*ageb*.geojson", "*ageb*.gpkg",
        "*manzana*.shp", "*manzana*.geojson"
    ])
    from sb_mexico.demand_sources import select_sources
    source_sets = {kind: select_sources(project_dir or national_data_dir, national_data_dir,
                                       kind, cfg.get('data_exclusions', []))
                   for kind in ('denue', 'cpv', 'ce', 'enoe', 'conapo')}
    denue_files, cpv_files, ce_files, enoe_files, conapo_files = (
        source_sets[kind] for kind in ('denue', 'cpv', 'ce', 'enoe', 'conapo'))
    placement_mode = validate_placement_mode(city_info.get("residential_placement", "legacy"))
    if placement_mode == "official_blocks":
        marco_files = discover_marco_layers(project_dir)
    if marco_files:
        console.print(f"-> Capas de Marco Geoestadístico detectadas: [green]{len(marco_files)}[/green] archivos.")

    # A. Macroeconomía (ENOE)
    tasa_pea = macro.get("tasa_pea")
    til_1 = macro.get("til_1_state")
    if (tasa_pea is None or til_1 is None) and enoe_files:
        enoe_data = parse_enoe_indicators(enoe_files[0])
        tasa_pea = tasa_pea or enoe_data["tasa_pea"]
        til_1 = til_1 or enoe_data["til_1"]

    tasa_pea = tasa_pea or 0.62
    til_1 = til_1 or 0.45
    console.print(f"-> Parámetros Macro: Tasa PEA = [green]{tasa_pea:.2%}[/green] | TIL1 (Informalidad) = [green]{til_1:.2%}[/green]")

    # B. Censo Económico 2024
    ce_benchmarks = macro.get("ce_2024_benchmarks", {})
    if not ce_benchmarks and ce_files:
        for cf in ce_files:
            parsed = parse_ce2024_municipal(cf)
            if parsed:
                ce_benchmarks = parsed
                break
        console.print(f"-> Benchmarks CE 2024 cargados automáticamente para [green]{len(ce_benchmarks)}[/green] municipios.")

    # C. Carga y Calibración DENUE
    if not denue_files:
        raise FileNotFoundError("No se encontró archivo de DENUE (*denue*.csv).")
    df_denue, audit_calib, workplace_report = load_workplaces(
        denue_files, bbox_dict, {**macro, 'til_1_state': til_1}, ce_benchmarks, ce_files, source_root=ROOT_DIR)
    console.print(f"-> DENUE cargado: [cyan]{len(df_denue):,}[/cyan] establecimientos en BBOX.")
    if workplace_report.get('automatic_selection'):
        notice = workplace_report['automatic_selection']
        console.print(f"-> Selección automática CE: {notice['effective_mode']}. {notice['reason']}")
    if workplace_report['mode'] == 'historical_transfer':
        console.print(f"[yellow]ATENCIÓN CE histórico: {workplace_report['transferred_establishments']:,} "
                      f"establecimientos transferidos; {workplace_report['fallback_establishments']:,} "
                      "conservan estimaciones DENUE (fuente completa, antes del BBOX).[/yellow]")
        from collections import Counter
        reasons = Counter(row['status'] for row in workplace_report['controls']
                          if row['status'] != 'TRANSFERRED_HISTORICAL_MEAN')
        console.print(f"-> Grupos sin transferencia por causa: {dict(reasons)}")
    elif workplace_report['mode'] == 'ce_bounded':
        fitted = sum(row['status'] == 'FITTED_DECLARED_COMPARABLE' for row in workplace_report['controls'])
        console.print(f"[yellow]ATENCIÓN: transferencia histórica CE DESACTIVADA. "
                      f"Estimaciones DENUE acotadas; {fitted} controles CE comparables ajustados.[/yellow]")
        for reason in workplace_report['control_gate_reasons']:
            console.print(f"-> Motivo CE: {reason}")

    # Imprimir tabla de calibración con desglose territorial BBOX
    tabla_calib = Table(title=f"Calibración de Empleo Municipal ({city_code})")
    tabla_calib.add_column("Cve", style="cyan")
    tabla_calib.add_column("Municipio", style="white")
    tabla_calib.add_column("DENUE Base", justify="right", style="yellow")
    tabla_calib.add_column("BBOX %", justify="right", style="blue")
    tabla_calib.add_column("H001A (BBOX)" if workplace_report['mode'] == 'legacy' else "Control: informe", justify="right", style="green")
    tabla_calib.add_column("Factor Micro" if workplace_report['mode'] == 'legacy' else "Factor total", justify="right", style="bold")
    tabla_calib.add_column("Estado", style="magenta")

    for cve, data in audit_calib.items():
        share_str = f"{data.get('share_bbox', 1.0):.1%}"
        h001a_val = data.get('h001a')
        tabla_calib.add_row(
            cve,
            data.get("nombre", "-"),
            f"{int(data['jobs_formal']):,}",
            share_str,
            f"{int(h001a_val):,}" if h001a_val else "-",
            f"{data['factor']:.3f}",
            data["status"]
        )
    console.print(tabla_calib)

    # D. Carga y Georreferenciación CPV 2020 con Proyecciones CONAPO
    if not cpv_files:
        raise FileNotFoundError("No se encontró archivo de Censo CPV 2020 (*RESAGEBURB*.csv o *censo*).")

    growth_factors = macro.get("growth_factors", {}).copy()
    conapo_projs = None
    projection_year = resolve_projection_year(macro)
    projection_report = dict(requested_year=projection_year, manual_factors=growth_factors)
    if conapo_files and macro.get('demographic_reference') is None:
        from sb_mexico.population_projection import resolve_population_factors
        conapo_projs = resolve_population_factors(conapo_files[0], cpv_files, macro, projection_report)
        projection_report['manual_factors'] = growth_factors
        projection_report['source_path'] = conapo_files[0]
        if conapo_projs:
            console.print(f"-> Proyecciones CONAPO cargadas automáticamente: [green]{len(conapo_projs)}[/green] municipios ({os.path.basename(conapo_files[0])}).")
            console.print(f"   Projection year: requested={projection_year}; effective={projection_report.get('effective_year')}; basis={projection_report.get('year_basis')}")

    df_cpv = load_cpv_demography(
        cpv_paths=cpv_files,
        df_denue=df_denue,
        bbox=bbox_dict,
        tasa_pea=tasa_pea,
        growth_factors={**(conapo_projs or {}), **growth_factors} if macro.get('demographic_reference') is None else {},
        conapo_projections=None,
        default_growth=macro.get("default_growth_factor", 1.0) if macro.get('demographic_reference') is None else 1.0,
        marco_paths=marco_files if marco_files else None,
        placement_mode=placement_mode,
        employment_mode=macro.get('residential_employment', 'legacy'),
        projection_year=projection_year
    )
    if macro.get('demographic_reference') is not None:
        from sb_mexico.demographic_reference import apply_reference
        df_cpv = apply_reference(df_cpv, cpv_files, macro, ROOT_DIR)
        projection_report.update(effective_year=2025, year_basis='observed_reference',
            demographic_reference=df_cpv.attrs['residential_employment']['demographic_reference'])
    total_cpv_pop = float(df_cpv['pobtot_adj'].sum()) if len(df_cpv) > 0 else 0.0
    total_cpv_pea = float(df_cpv['pea_real'].sum()) if len(df_cpv) > 0 else 0.0
    if conapo_projs and projection_report.get('year_basis') == 'unverified':
        automatic_muns = sorted(set(df_cpv.cve_mun_clean) & set(conapo_projs) - set(growth_factors))
        if automatic_muns:
            raise ValueError('CONAPO source has no year column. Confirm macroeconomics.conapo_source_year '
                             f'before using automatic factors for municipalities {automatic_muns}')
    projection_report['effective_factors'] = {str(k): float(v) for k, v in df_cpv.groupby('cve_mun_clean')['growth'].first().items()}
    with open(os.path.join(out_dir, 'population_projection_report.json'), 'w', encoding='utf-8') as f:
        json.dump(projection_report, f, ensure_ascii=False, indent=2)
    console.print(f"-> Censo CPV cargado y georreferenciado: [cyan]{len(df_cpv):,}[/cyan] manzanas habitadas | [bold green]{int(total_cpv_pop):,}[/bold green] hab. proyectados (PEA base: [bold green]{int(total_cpv_pea):,}[/bold green]).")
    placement_report = df_cpv.attrs.get("residential_placement")
    employment_report = df_cpv.attrs.get('residential_employment')
    if employment_report is not None:
        import hashlib
        employment_report['effective_config_sha256'] = hashlib.sha256(
            json.dumps(cfg, sort_keys=True, ensure_ascii=False).encode('utf-8')).hexdigest()
        attach_source_context(employment_report, config_path, projection_report,
                              conapo_files[:1] if macro.get('demographic_reference') is None else [])
        console.print('-> Residential employment: census_employed (projected employed residents)')
    if placement_report is not None:
        console.print("-> Residential placement: official_blocks (active)")
        for source, values in placement_report["sources_retained"].items():
            console.print(f"   {source}: {values['blocks']:,} blocks | {values['population']:,.1f} residents | {values['pea']:,.1f} PEA")
        console.print(f"   Unlocated: {placement_report['unlocated']} | Outside BBOX: {placement_report['outside_bbox']}")

    # =========================================================================
    # 3. MALLA ESPACIAL, SNAPPING VIAL Y FUSIÓN DE POIS
    # =========================================================================
    console.print(f"\n[bold yellow]3. Malla Espacial y Snapping Vial[/bold yellow]")

    roads_path = os.path.join(out_dir, "roads.geojson")
    if not os.path.exists(roads_path) and os.path.exists(os.path.join(src_dir, "roads.geojson")):
        roads_path = os.path.join(src_dir, "roads.geojson")

    if os.path.exists(roads_path):
        roads_gdf = gpd.read_file(roads_path)
        console.print(f"-> Snapping vial activado: [cyan]{len(roads_gdf):,}[/cyan] segmentos de vía ({os.path.basename(roads_path)}).")
    else:
        roads_gdf = gpd.GeoDataFrame(geometry=[], crs="EPSG:4326")
        console.print("[yellow]-> roads.geojson no encontrado. La malla de demanda se posicionará en los centroides urbanos sin snapping vial.[/yellow]")

    grid_size = city_info.get("grid_size", 0.0025)
    raw_seed = city_info.get("seed", macro.get("seed", 42))
    try:
        seed = int(raw_seed)
    except (ValueError, TypeError):
        seed = 42

    affluence_zones = cfg.get("affluence_zones", [])
    if affluence_zones:
        enabled_zones = [z for z in affluence_zones if z.get("enabled", True)]
        console.print(f"-> Zonas de Alta Afluencia detectadas: [yellow]{len(enabled_zones)}[/yellow] activas ({len(affluence_zones)} totales).")
        tabla_az = Table(title=f"Zonas de Alta Afluencia ({city_code})")
        tabla_az.add_column("ID / Nombre", style="cyan")
        tabla_az.add_column("Arquetipo", style="magenta")
        tabla_az.add_column("Multiplicador", justify="right", style="bold yellow")
        tabla_az.add_column("Bono Alcance", justify="right", style="blue")
        tabla_az.add_column("Modo", style="white")
        for az in affluence_zones:
            status = "[green]Activa[/green]" if az.get("enabled", True) else "[dim]Desactivada[/dim]"
            mult_str = f"{float(az.get('multiplier', 1.0)):.1f}x"
            reach_str = f"+{int(float(az.get('reach_bonus', 0.0)) * 100)}%"
            tabla_az.add_row(
                f"{az.get('name', az.get('id', 'Zona'))} ({status})",
                az.get("archetype", "custom"),
                mult_str,
                reach_str,
                az.get("target_mode", "MULTIPLIER")
            )
        console.print(tabla_az)

    exclusion_zones = cfg.get("exclusion_zones", [])
    if exclusion_zones:
        enabled_excl = [z for z in exclusion_zones if z.get("enabled", True)]
        console.print(f"-> Zonas de Exclusión detectadas: [bold red]{len(enabled_excl)}[/bold red] activas ({len(exclusion_zones)} totales) - Sin simulación de demanda en sus perímetros.")

    grid_merge_report, cohort_merge_report, balancing_reports = {}, {}, []
    demand_points, poi_audit = build_demand_grid(
        df_denue=df_denue,
        df_cpv=df_cpv,
        special_pois=pois_cfg,
        roads_gdf=roads_gdf,
        grid_size=grid_size,
        min_residents=city_info.get("min_residents", 10),
        min_jobs=city_info.get("min_jobs", 3),
        seed=seed,
        affluence_zones=affluence_zones,
        exclusion_zones=exclusion_zones,
        urban_core_polygon=city_info.get("urban_core_polygon"),
        restrict_demand_to_urban_core=city_info.get("restrict_demand_to_urban_core", True),
        isolated_zones=cfg.get('isolated_zones', city_info.get('isolated_zones', [])),
        merge_diagnostics=grid_merge_report
    )

    console.print(f"-> Nodos de demanda consolidados: [green]{len(demand_points):,}[/green]")
    if employment_report is not None:
        employment_report['grid'] = grid_accounting(
            df_cpv, demand_points, exclusion_zones, city_info.get('urban_core_polygon'),
            city_info.get('restrict_demand_to_urban_core', True))
        employment_report['attraction_jobs_before_simulation'] = sum(p.get('jobs', 0) for p in demand_points)
    if placement_report is not None:
        placement_report["grid"] = grid_accounting(
            df_cpv, demand_points, exclusion_zones,
            city_info.get("urban_core_polygon"),
            city_info.get("restrict_demand_to_urban_core", True))
        with open(os.path.join(out_dir, "residential_placement_report.json"), "w", encoding="utf-8") as f:
            json.dump(placement_report, f, ensure_ascii=False, indent=2)
        console.print(f"   Residential grid accounting: {placement_report['grid']}")

    if poi_audit:
        tabla_poi = Table(title=f"Auditoría de POIs Especiales ({city_code})")
        tabla_poi.add_column("ID", style="cyan")
        tabla_poi.add_column("Modo", style="magenta")
        tabla_poi.add_column("Manual", justify="right", style="yellow")
        tabla_poi.add_column("DENUE Absorbido", justify="right", style="blue")
        tabla_poi.add_column("Final Asignado", justify="right", style="bold green")
        tabla_poi.add_column("Diagnóstico", style="white")
        for p in poi_audit:
            tabla_poi.add_row(p["id"], p["mode"], f"{p['manual']:,}", f"{p['absorbed']:,}", f"{p['final_jobs']:,}", p["status"])
        console.print(tabla_poi)

    # =========================================================================
    # 4. MODELO GRAVITATORIO Y GENERACIÓN DE COHORTES (MULTINOMIAL)
    # =========================================================================
    console.print(f"\n[bold yellow]4. Modelo Gravitatorio y Generación de Cohortes (Multinomial)[/bold yellow]")

    isolated_zones = cfg.get("isolated_zones", cfg.get("city", {}).get("isolated_zones", []))
    if isolated_zones:
        console.print(f"-> Zonas topológicas aisladas detectadas: [cyan]{len(isolated_zones)}[/cyan] zonas.")
    console.print("-> Motor Gravitatorio Doblemente Acotado (Furness / IPFP): [green]Habilitado[/green]")

    workplace_report['attraction_jobs_before_simulation'] = sum(p.get('jobs', 0) for p in demand_points)
    total_pea = sum(p.get("pea_15ymas", 0) for p in demand_points)
    budget_zones = assign_zones(np.array([p['location'] for p in demand_points]), isolated_zones or [])
    zone_budgets = {}
    for point, zone in zip(demand_points, budget_zones):
        zone_budgets[int(zone)] = zone_budgets.get(int(zone), 0) + int(point.get('pea_15ymas', 0))
    territorial_report = []

    target_pop_size = macro.get("target_pop_size", 180)
    max_pop_size = macro.get("max_pop_size", 200)
    min_pop_size = macro.get("min_pop_size", 25)

    console.print(f"-> Escala canónica de cohortes: [cyan]min_pop_size = {min_pop_size} | target_pop_size = {target_pop_size} | max_pop_size = {max_pop_size} | seed = {seed}[/cyan] (PEA Total: {total_pea:,})")

    config_beta = macro.get("gravity_beta")
    is_auto = config_beta is None or str(config_beta).strip().lower() in ("auto", "none", "")
    effective_max_dist = sanitize_max_distance_km(macro.get("max_distance_km"), default=55.0)

    if is_auto:
        beta_diag = recommend_gravity_beta(
            bbox=bbox_list,
            demand_points=demand_points,
            isolated_zones=isolated_zones,
            max_distance_km=effective_max_dist,
        )
        effective_beta = float(beta_diag.get("recommended_beta", 0.12))
        rec_m = beta_diag.get("metrics", {})
        console.print(
            f"-> Fricción espacial [bold green]AUTO-CALIBRADA[/]: beta = [bold green]{effective_beta:.3f}[/] "
            f"({beta_diag.get('label', '')} | Rg = {rec_m.get('combined_rg_km', 0.0):.1f} km, "
            f"Elongación = {rec_m.get('elongation_ratio', 1.0):.1f}x, "
            f"Mediana esperada: {beta_diag.get('expected_median_km', 'N/A')})"
        )
    else:
        effective_beta = float(config_beta)
        beta_diag = recommend_gravity_beta(bbox=bbox_list)
        rec_val = beta_diag.get("recommended_beta", 0.12)
        console.print(
            f"-> Fricción espacial YAML: [cyan]beta = {effective_beta:.3f}[/] "
            f"(Referencia morfológica BBOX: {rec_val:.3f} [{beta_diag.get('label', '')}])"
        )

    from .config_defaults import DEFAULT_OD_ALLOCATION, validate_od_allocation_mode
    allocation_mode = validate_od_allocation_mode(macro.get('od_allocation', DEFAULT_OD_ALLOCATION))
    initial_allocation_points = [dict(point) for point in demand_points]
    allocation_report = None
    point_mapping = {}
    raw_pops = simulate_gravity_demand(
        demand_points=demand_points,
        beta=effective_beta,
        max_distance_km=effective_max_dist,
        min_pop_size=min_pop_size,
        max_pop_size=max_pop_size,
        target_pop_size=target_pop_size,
        seed=seed,
        isolated_zones=isolated_zones,
        affluence_zones=affluence_zones,
        furness_iterations=macro.get("furness_iterations", 15),
        furness_tol=macro.get("furness_tol", 0.02),
        road_index=None,
        balancing_diagnostics=balancing_reports
    )

    for balance in balancing_reports:
        if balance.get('target_adjusted'):
            console.print(f"[yellow]-> Zona {balance['zone']}: objetivos de atracción ajustados al presupuesto alcanzable; "
                          f"masa redistribuida {balance['target_adjustment_half_l1']:,.1f}. "
                          "Objetivos originales y efectivos registrados; no son conteos observados.[/yellow]")
        console.print(f"-> Balance de empleo zona {balance['zone']}: {balance.get('status', 'unknown')}; "
                      f"error esperado de destinos {balance.get('column_relative_error', 0):.2%} "
                      f"(tolerancia {balance.get('tolerance', 0):.2%}).")

    console.print(f"-> Pipeline Canónico de Consolidación y Escala Subway Builder:")
    raw_pop_count = len(raw_pops)

    # 1. Clustering espacial de puntos contiguos (Colin's method)
    demand_points, pops = cluster_demand_points(
        demand_points, raw_pops, isolated_zones=isolated_zones,
        exclusion_zones=exclusion_zones,
        urban_core_polygon=city_info.get('urban_core_polygon') if city_info.get('restrict_demand_to_urban_core', True) else None,
        mapping_diagnostics=point_mapping)

    for pop in pops:
        if pop['size'] > 0 and pop['residenceId'] == pop['jobId']:
            raise ValueError(f"{pop.get('id', '?')}: self-commute "
                             f"{pop['residenceId']}->{pop['jobId']}, size={pop['size']}")

    # 2. Consolidación de micro-flujos residuales hacia nodos principales
    if allocation_mode == 'balanced_integer_v1':
        from .od_allocation import finalize_integer_od, validate_integer_margins
        pops, allocation_report = finalize_integer_od(
            initial_allocation_points, demand_points, pops, point_mapping, balancing_reports,
            max_distance_km=effective_max_dist, beta=effective_beta,
            isolated_zones=isolated_zones, max_pop_size=max_pop_size, min_pop_size=min_pop_size)
        console.print('[green]-> Márgenes enteros del modelo preservados; destinos estimados. '
                      'Residuos pequeños conservados en su par O/D.[/green]')
    else:
        demand_points, pops = consolidate_small_pops(demand_points, pops, min_pop_size=min_pop_size,
                                                   max_pop_size=max_pop_size, isolated_zones=isolated_zones,
                                                   merge_diagnostics=cohort_merge_report)

    # 3. Fusión de viajes idénticos
    pops = merge_identical_commutes(pops, min_pop_size=min_pop_size, max_pop_size=max_pop_size, include_driving_path=include_driving_path)
    if allocation_report is not None:
        validate_integer_margins(pops, allocation_report)
        allocation_report.update(cohorts=len(pops),
            small_cohorts=sum(pop['size'] < min_pop_size for pop in pops))

    # 4. Sincronización 1:1 entre display (residents, jobs) y simulación real
    demand_points, pops = sync_demand_points_and_pops(demand_points, pops, remove_orphans=True, include_driving_path=include_driving_path)
    validate_exported_commutes(pops, demand_points, total_pea)
    if allocation_report is not None:
        validate_integer_margins(pops, allocation_report)

    total_viajeros = sum(p["size"] for p in pops)

    console.print(f"   • Cohortes generadas: de [yellow]{raw_pop_count:,}[/yellow] a [green]{len(pops):,}[/green] pops consolidados.")
    console.print(f"   • Nodos de demanda activos: [green]{len(demand_points):,}[/green] puntos (display 1:1 sincronizado).")
    console.print(f"   • Total de Pasajeros Activos: [bold green]{total_viajeros:,}[/bold green] (PEA Total: {total_pea:,})")

    # Validación de conservación estricta de masa
    if total_viajeros != total_pea:
        raise ValueError(f"Inconsistencia de masa: {total_viajeros} viajeros vs {total_pea} PEA")

    # Desglose Tabular por Masa Territorial y Zonas Aisladas
    if isolated_zones:
        coords_arr = np.array([p["location"] for p in demand_points], dtype=np.float64)
        dp_zones = assign_zones(coords_arr, isolated_zones)
        zone_names = {0: "Continente / Base"}
        for idx, z in enumerate(isolated_zones, start=1):
            zone_names[idx] = z.get("name", z.get("id", f"Zona {idx}"))

        tabla_zonas = Table(title="Auditoría de Demanda por Masa Territorial / Aislamiento", header_style="bold magenta")
        tabla_zonas.add_column("Masa / Zona", style="cyan")
        tabla_zonas.add_column("Puntos", justify="right", style="white")
        tabla_zonas.add_column("Salidas", justify="right", style="blue")
        tabla_zonas.add_column("Presupuesto origen", justify="right", style="yellow")
        tabla_zonas.add_column("Llegadas", justify="right", style="green")
        tabla_zonas.add_column("Viajeros", justify="right", style="bold green")
        tabla_zonas.add_column("Cohortes", justify="right", style="dim white")
        tabla_zonas.add_column("Balance Masa", justify="center", style="bold")

        dp_id_to_zone = {p["id"]: dp_zones[idx] for idx, p in enumerate(demand_points)}

        for z_idx in sorted(zone_names.keys()):
            pts_in_zone = [p for idx, p in enumerate(demand_points) if dp_zones[idx] == z_idx]
            if not pts_in_zone:
                continue
            z_res = sum(p.get("residents", 0) for p in pts_in_zone)
            z_pea = zone_budgets.get(z_idx, 0)
            z_jobs = sum(p.get("jobs", 0) for p in pts_in_zone)
            z_viajeros = sum(p["size"] for p in pops if dp_id_to_zone.get(p["residenceId"]) == z_idx)
            z_cohortes = sum(1 for p in pops if dp_id_to_zone.get(p["residenceId"]) == z_idx)
            territorial_report.append(dict(zone=int(z_idx), name=zone_names[z_idx], origin_budget=z_pea, travelers=z_viajeros, delta=z_viajeros-z_pea))
            bal_str = "[green]Δ = 0[/green]" if z_viajeros == z_pea else f"[red]Δ = {z_viajeros - z_pea}[/red]"

            tabla_zonas.add_row(
                zone_names[z_idx],
                f"{len(pts_in_zone):,}",
                f"{z_res:,}",
                f"{z_pea:,}",
                f"{z_jobs:,}",
                f"{z_viajeros:,}",
                f"{z_cohortes:,}",
                bal_str
            )
        console.print(tabla_zonas)

    # =========================================================================
    # 5. ENRIQUECIMIENTO CANÓNICO DE RUTAS VIALES (OSRM)
    # =========================================================================
    console.print(f"\n[bold yellow]5. Enriquecimiento Canónico de Rutas Viales (OSRM)[/bold yellow]")
    pbf_candidates = find_sources(["*.osm.pbf"])
    osm_pbf = pbf_candidates[0] if pbf_candidates else None
    docker_avail, docker_env = is_docker_available()

    osrm_applied = False
    routing_report = {}
    fallback_reason = 'missing_pbf' if not osm_pbf else 'docker_unavailable'
    if osm_pbf and docker_avail:
        console.print(f"-> Docker en WSL 2 detectado ({docker_env}). Preparando red vial canónica OSRM...")
        prep_ok, osrm_dir = prepare_osrm_network_wsl(
            city_code=city_code,
            osm_pbf_path=osm_pbf,
            bbox=bbox_list,
            force_rebuild=False
        )
        if prep_ok:
            console.print(f"-> Iniciando microservicio OSRM daemon en WSL...")
            if start_osrm_daemon_wsl(city_code=city_code, port=5000):
                try:
                    console.print(f"-> Consultando rutas reales para {len(pops):,} cohortes de viajeros...")
                    osrm_ok, osrm_fb = enrich_pops_with_osrm(
                        pops=pops,
                        demand_points=demand_points,
                        osrm_url="http://127.0.0.1:5000",
                        include_driving_path=include_driving_path,
                        diagnostics=routing_report
                    )
                    console.print(
                        f"   • Rutas OSRM exactas (geometría y tiempos reales): [green]{osrm_ok:,}[/green]\n"
                        f"   • Rutas con fallback canónico (1.3× @ 40 km/h): [yellow]{osrm_fb:,}[/yellow]"
                    )
                    osrm_applied = True
                finally:
                    stop_osrm_daemon_wsl(city_code=city_code)
            else:
                fallback_reason = 'daemon_start_failed'
                console.print("[yellow][WARN] No fue posible levantar el daemon OSRM. Se aplicará fallback canónico.[/yellow]")
        else:
            fallback_reason = 'network_prepare_failed'
            console.print("[yellow][WARN] No fue posible preparar la red OSRM en WSL. Se aplicará fallback canónico.[/yellow]")
    else:
        if not osm_pbf:
            console.print("[dim]-> Archivo OSM PBF no encontrado. Aplicando fallback canónico directo.[/dim]")
        elif not docker_avail:
            console.print("[dim]-> Docker en WSL 2 no disponible. Aplicando fallback canónico directo.[/dim]")

    if not osrm_applied:
        console.print("-> Aplicando métricas canónicas Colin de respaldo (1.3× circuidad @ 40 km/h flujo libre)...")
        dp_locs = {p["id"]: p["location"] for p in demand_points}
        import math
        for p in pops:
            o_loc = dp_locs.get(p.get("residenceId"))
            d_loc = dp_locs.get(p.get("jobId"))
            if o_loc and d_loc:
                cos_lat = math.cos(math.radians((o_loc[1] + d_loc[1]) / 2.0))
                dx_m = (d_loc[0] - o_loc[0]) * 111_320.0 * cos_lat
                dy_m = (d_loc[1] - o_loc[1]) * 110_574.0
                euclid_m = math.hypot(dx_m, dy_m)
                fb_dist, fb_sec = calculate_canonical_driving_fallback(euclid_m)
                p["drivingDistance"] = fb_dist
                p["drivingSeconds"] = fb_sec

    if not osrm_applied:
        from .osrm import summarize_routing_provenance
        routing_report = summarize_routing_provenance(pops, {(p['residenceId'], p['jobId']): ('canonical', fallback_reason) for p in pops})
    fallback_travelers = sum(v['travelers'] for k, v in routing_report.get('totals', {}).items() if k.startswith('canonical:'))
    console.print(f'-> Respaldo vial estimado: {fallback_travelers:,} viajeros ({fallback_travelers / max(1, total_viajeros):.2%}).')

    # =========================================================================
    # 5.1. LABORATORIO EXPERIMENTAL: COMPETITIVIDAD MODAL (AUTO VS. METRO)
    # =========================================================================
    modal_exp_cfg = macro.get("modal_experiment") or cfg.get("modal_experiment")
    if modal_exp_cfg and modal_exp_cfg.get("enabled"):
        preset_name = modal_exp_cfg.get("preset", "custom")
        apply_modal_competitiveness_experiment(pops, modal_exp_cfg)
        v_speed = modal_exp_cfg.get("traffic_speed_kmh", 22.0)
        p_motor = modal_exp_cfg.get("motorization_rate", 0.40)
        console.print(f"\n[bold magenta]• Laboratorio Experimental de Competitividad Modal Activo:[/bold magenta]")
        console.print(
            f"   [magenta]-> Preset: [bold]{preset_name}[/bold] | "
            f"Velocidad Tráfico: [bold]{v_speed} km/h[/bold] | "
            f"Tasa Motorización: [bold]{int(round(float(p_motor)*100))}%[/bold][/magenta]"
        )

    # Salvaguarda de integridad física espacial: Auto-sanar cualquier anomalía residual post-clustering
    dp_locs = {p["id"]: p["location"] for p in demand_points}
    healed_count = 0
    import math
    for p in pops:
        r_id = p.get("residenceId")
        j_id = p.get("jobId")
        if r_id == j_id:
            continue
        o_loc = dp_locs.get(r_id)
        d_loc = dp_locs.get(j_id)
        if not o_loc or not d_loc:
            continue
        cos_lat = math.cos(math.radians((o_loc[1] + d_loc[1]) / 2.0))
        dx_m = (d_loc[0] - o_loc[0]) * 111_320.0 * cos_lat
        dy_m = (d_loc[1] - o_loc[1]) * 110_574.0
        euclid_m = math.hypot(dx_m, dy_m)
        d_road = p.get("drivingDistance", 0)
        if (euclid_m > 500.0 and d_road < (0.70 * euclid_m)) or (euclid_m > 250.0 and d_road < 150):
            fb_dist, fb_sec = calculate_canonical_driving_fallback(euclid_m)
            p["drivingDistance"] = fb_dist
            p["drivingSeconds"] = fb_sec
            healed_count += 1

    if healed_count > 0:
        console.print(f"   [yellow]• Invariantes físicas:[/yellow] {healed_count} cohorte(s) con anomalía post-clustering auto-sanadas al canon Colin.")

    # =========================================================================
    # 5.2. AUDITORÍA DE DISTRIBUCIÓN DE DISTANCIAS DE VIAJE (COLIN MILLER STANDARD)
    # =========================================================================
    distrib = calculate_commute_distance_distribution(pops, demand_points)
    tabla_tld = Table(
        title="Auditoría de Curva de Distancias de Viaje (Trip Length Distribution - Colin Miller Standard)",
        header_style="bold cyan"
    )
    tabla_tld.add_column("Estrato de Movilidad", style="white")
    tabla_tld.add_column("Rango", style="cyan")
    tabla_tld.add_column("Viajeros", justify="right", style="green")
    tabla_tld.add_column("Participación", justify="right", style="bold yellow")
    tabla_tld.add_column("Cohortes", justify="right", style="dim white")
    tabla_tld.add_column("Barra de Distribución", style="magenta")

    for b in distrib.get("brackets", []):
        pct = b["percentage"]
        bar_len = int(round(pct / 4.0))
        bar_str = "=" * bar_len + "-" * max(0, 25 - bar_len)
        tabla_tld.add_row(
            b["category"],
            b["label"],
            f"{b['commuters']:,}",
            f"{pct:.1f}%",
            f"{b['pops_count']:,}",
            bar_str
        )
    console.print(tabla_tld)
    console.print(
        f"   • Mediana Ponderada (P50): [bold green]{distrib['median_km']:.1f} km[/bold green] "
        f"([dim]P25: {distrib['p25_km']:.1f} km | P75: {distrib['p75_km']:.1f} km | P95: {distrib['p95_km']:.1f} km[/dim])\n"
        f"   • Promedio Ponderado: [cyan]{distrib['mean_km']:.1f} km[/cyan] | Tiempo Medio Manejo: [cyan]{distrib['mean_minutes']:.1f} min[/cyan]\n"
        f"   • Perfil Metropolitano: [bold]{distrib['profile_label']}[/bold]"
    )

    # =========================================================================
    # 6. SANITIZACIÓN NATIVA CON DEPOT Y EXPORTACIÓN
    # =========================================================================
    console.print(f"\n[bold yellow]6. Sanitización y Generación de Archivos[/bold yellow]")

    # Auditoría estricta de integridad física y espacial antes de tocar disco
    validate_cohort_spatial_integrity(pops, demand_points)
    validate_exported_commutes(pops, demand_points, total_pea)

    # Centrado de Cámara (initialViewState):
    # Si el usuario configuró manualmente initial_center en el Wizard, se respeta con máxima prioridad.
    manual_center = city_info.get("initial_center")
    if manual_center and isinstance(manual_center, (list, tuple)) and len(manual_center) == 2:
        try:
            center_lon = float(manual_center[0])
            center_lat = float(manual_center[1])
            console.print(f"[cyan]-> Cámara inicial configurada manualmente:[/] lon={center_lon:.5f}, lat={center_lat:.5f}")
        except (ValueError, TypeError):
            manual_center = None

    if not manual_center:
        # Cálculo del Baricentro Urbano Ponderado por Actividad Humana (Cámara)
        total_mass = sum(p["residents"] + 1.5 * p["jobs"] for p in demand_points)
        if total_mass > 0:
            center_lon = sum(p["location"][0] * (p["residents"] + 1.5 * p["jobs"]) for p in demand_points) / total_mass
            center_lat = sum(p["location"][1] * (p["residents"] + 1.5 * p["jobs"]) for p in demand_points) / total_mass
        else:
            center_lon = (bbox_dict["min_lon"] + bbox_dict["max_lon"]) / 2.0
            center_lat = (bbox_dict["min_lat"] + bbox_dict["max_lat"]) / 2.0

    # Sanitización de drivingPath y validación de límites de memoria en V8 (Subway Builder)
    if not include_driving_path:
        for p in pops:
            p.pop("drivingPath", None)
    elif len(pops) > 20000:
        console.print(
            f"[bold red][ADVERTENCIA][/bold red] 'include_driving_path' está habilitado con {len(pops):,} cohortes.\n"
            f"   El archivo demand_data.json resultante probablemente excederá el límite de 512 MB de V8 (Chromium)\n"
            f"   y provocará que Subway Builder descarte la demanda al iniciar el juego."
        )

    clean_demand_points = sanitize_demand_points(demand_points)
    if allocation_report is not None:
        validate_integer_margins(pops, allocation_report)
    with open(os.path.join(out_dir, 'od_allocation_report.json'), 'w', encoding='utf-8') as f:
        json.dump(allocation_report or dict(schema_version=1, mode='legacy'), f, ensure_ascii=False, indent=2)
    workplace_report['simulation'] = dict(exported_commuters=total_viajeros,
        exported_display_jobs=sum(p.get('jobs', 0) for p in clean_demand_points),
        semantics='Realized model commuters, not measured CE workplace counts')
    with open(os.path.join(out_dir, 'workplace_employment_report.json'), 'w', encoding='utf-8') as f:
        json.dump(workplace_report, f, ensure_ascii=False, indent=2)
    if employment_report is not None:
        employment_report['simulation'] = dict(
            origin_budget=total_pea, exported_commuters=total_viajeros,
            exported_display_jobs=sum(p.get('jobs', 0) for p in clean_demand_points),
            exported_display_residents=sum(p.get('residents', 0) for p in clean_demand_points),
            semantics='Realized model commuters; destination counts are not observed census marginals.')
    # Always replace the sidecar so a legacy rebuild cannot expose stale
    # candidate provenance from a previous run in the same output directory.
    with open(os.path.join(out_dir, 'residential_employment_report.json'), 'w', encoding='utf-8') as f:
        json.dump(employment_report if employment_report is not None else dict(
            schema_version=1, mode='legacy', semantics='Projected 15+ population times active-population rate',
            model_year=projection_year, tasa_pea=tasa_pea, exported_commuters=total_viajeros),
            f, ensure_ascii=False, indent=2)
    with open(os.path.join(out_dir, 'demand_pipeline_report.json'), 'w', encoding='utf-8') as f:
        json.dump(dict(denue_identity=df_denue.attrs.get('source_identity'),
                       census_identity=df_cpv.attrs.get('source_identity'),
                       grid_merges=grid_merge_report, cohort_merges=cohort_merge_report,
                       employment_balancing=balancing_reports, od_allocation=allocation_report,
                       territorial_accounting=territorial_report, routing=routing_report, population_projection=projection_report,
                       residential_employment=employment_report,
                       workplace_employment=workplace_report,
                       points=len(demand_points), cohorts=len(pops), commuters=total_viajeros),
                  f, ensure_ascii=False, indent=2)
    cfg_out_path = os.path.join(out_dir, "config.json")
    demand_out_path = os.path.join(out_dir, "demand_data.json")

    clean_demand_points = sanitize_demand_points(demand_points)
    demand_payload = {"points": clean_demand_points, "pops": pops}

    try:
        from depot.demand import DemandData
        demand_payload = DemandData.sanitize(demand_payload)
    except Exception:
        pass

    with open(demand_out_path, "w", encoding="utf-8") as f:
        json.dump(demand_payload, f, separators=(',', ':'))

    config_data = {
        "name": city_info.get("name", city_code),
        "code": city_code,
        "description": city_info.get("description", f"Mapa de {city_info.get('name', city_code)}"),
        "bbox": [float(x) for x in bbox_list[:4]],
        "country": str(city_info.get("country", "MX") or "MX").upper()[:2],
        "population": int(total_viajeros),
        "minZoom": compute_effective_min_zoom(city_info, bbox_list),
        "initialViewState": {
            "zoom": float(city_info.get("initial_zoom", 12.0)),
            "latitude": round(float(center_lat), 5),
            "longitude": round(float(center_lon), 5),
            "pitch": 0,
            "bearing": 0
        },
        "creator": city_info.get("creator", "Subway Builder México v7.2"),
        "version": "7.2.0"
    }
    with open(cfg_out_path, "w", encoding="utf-8") as f:
        json.dump(config_data, f, indent=2, ensure_ascii=False)

    if allocation_report is not None:
        with open(demand_out_path, encoding='utf-8') as stream:
            validate_integer_margins(json.load(stream)['pops'], allocation_report)

    # B. Generación y Validación de Metadatos de Demanda Especial (Subway Builder Modded Standard)
    sp_doc = None
    if pois_cfg:
        sp_doc = generate_special_demand_points_doc(
            map_code=city_code,
            special_pois_cfg=pois_cfg,
            demand_points=demand_points
        )
        is_valid, validation_errors = validate_special_demand_points(sp_doc)
        if not is_valid:
            console.print(f"[bold red][WARN] Advertencia de validación en Special Demand Points ({len(validation_errors)} errores):[/bold red]")
            for err in validation_errors:
                console.print(f"  - [red]{err}[/red]")
        else:
            console.print(f"[green][OK][/green] Validación Special Demand Schema: [bold green]OK ({len(sp_doc['points'])} POIs conformes con @subway-builder-modded/special-demand-schemas)[/bold green]")

        sp_out_path = os.path.join(out_dir, "special_demand_points.json")
        save_special_demand_points(sp_doc, sp_out_path)

    # Generación de metadatos .railyard_map/ y ficha técnica description.md
    from sb_mexico.special_demand import write_railyard_metadata_dir, generate_railyard_description_md
    if sp_doc:
        write_railyard_metadata_dir(out_dir, sp_doc)
    city_summary_info = {
        **city_info,
        "code": city_code,
        "bbox": bbox_list,
        "version": "7.2.0"
    }
    generate_railyard_description_md(
        city_info=city_summary_info,
        demand_payload=demand_payload,
        special_demand_points_doc=sp_doc,
        out_dir=out_dir
    )
    console.print("[green][OK][/green] Ficha técnica Railyard ([bold]description.md[/bold]) y metadatos generados exitosamente.")

    # =========================================================================
    # 7. EMPAQUETADO EN ARCHIVO ZIP FINAL
    # =========================================================================
    if skip_packaging:
        return demand_out_path
    return package_demand_outputs(out_dir, city_code, demand_out_path, clean_demand_points, pops, total_viajeros, allocation_report)


def package_demand_outputs(out_dir, city_code, demand_out_path, clean_demand_points, pops, total_viajeros, allocation_report=None):
    """Unchanged package contract, shared by both demand engines."""
    zip_name = f"{city_code}.zip"
    zip_path = os.path.join(out_dir, zip_name)

    # Validación de artefactos generados
    mandatory_data_files = ["config.json", "demand_data.json"]
    missing_data = [f for f in mandatory_data_files if not os.path.exists(os.path.join(out_dir, f))]
    if missing_data:
        raise RuntimeError(f"Faltan artefactos esenciales de demanda en '{out_dir}': {', '.join(missing_data)}")

    mandatory_map_files = [f"{city_code}.pmtiles", "roads.geojson"]
    missing_map = [f for f in mandatory_map_files if not os.path.exists(os.path.join(out_dir, f))]

    if missing_map:
        console.print(Panel.fit(
            f"[bold green]¡DEMANDA Y CONFIGURACIÓN GENERADAS EXITOSAMENTE AL 100%![/bold green]\n"
            f"Archivos exportados a: [cyan]{out_dir}[/cyan]\n"
            f"• demand_data.json: {len(clean_demand_points):,} nodos | {len(pops):,} cohortes | {total_viajeros:,} viajeros\n"
            f"• config.json: Viewport baricéntrico y metadatos listos para el Visor (Paso 6)\n\n"
            f"[yellow]Nota para el paquete final del juego ({zip_name}):[/yellow]\n"
            f"Para generar el .zip importable a Subway Builder se requieren: {', '.join(missing_map)}.\n"
            f"Puedes compilar la cartografía en WSL/Linux o colocar los archivos generados en la carpeta del proyecto.",
            style="yellow"
        ))
        return demand_out_path

    try:
        from sb_mexico.thumbnail import generate_city_thumbnail
        generate_city_thumbnail(out_dir)
    except Exception as thumb_err:
        console.print(f"[yellow][WARN] No se pudo generar thumbnail.svg: {thumb_err}[/yellow]")

    files_to_pack = [
        "config.json",
        "demand_data.json",
        "special_demand_points.json",
        "description.md",
        "thumbnail.svg",
        f"{city_code}.pmtiles",
        "buildings_index.bin.gz",
        "roads.geojson",
        "runways_taxiways.geojson",
        "ocean_depth_index.json.gz"
    ]

    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zipf:
        for fname in files_to_pack:
            fpath = os.path.join(out_dir, fname)
            if os.path.exists(fpath):
                zipf.write(fpath, arcname=fname)
                console.print(f"  + Empaquetado: [dim]{fname}[/dim]")

        railyard_dir = os.path.join(out_dir, ".railyard_map")
        if os.path.isdir(railyard_dir):
            for r_name in ["special_demand_points.json", "special_demand_types.json"]:
                r_path = os.path.join(railyard_dir, r_name)
                if os.path.exists(r_path):
                    zipf.write(r_path, arcname=f".railyard_map/{r_name}")
                    console.print(f"  + Empaquetado metadatos Railyard: [dim].railyard_map/{r_name}[/dim]")

    if allocation_report is not None:
        from .od_allocation import validate_integer_margins
        with zipfile.ZipFile(zip_path) as archive:
            delivered = json.loads(archive.read('demand_data.json'))
        validate_integer_margins(delivered['pops'], allocation_report)

    console.print(Panel.fit(
        f"[bold green]¡PAQUETE {zip_name} GENERADO CON ÉXITO![/bold green]\n"
        f"Listo para importar en Kronifer's Map Manager / Railyard.",
        style="green"
    ))

    return zip_path


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Subway Builder México Pipeline")
    parser.add_argument("config", help="Ruta al archivo YAML de la ciudad")
    parser.add_argument("--skip-map", action="store_true", help="Omitir compilación cartográfica")
    parser.add_argument("--labels-only", action="store_true", help="Compilar únicamente toponimia y etiquetas sobre mapa base existente")
    parser.add_argument("--skip-demand", action="store_true", help="Reutilizar demanda existente sin re-simular")
    parser.add_argument("--skip-packaging", action="store_true", help="Omitir generación del archivo ZIP final")
    parser.add_argument("--output-dir", default=".", help="Directorio de salida")
    parser.add_argument("--data-dir", default=None, help="Directorio de datos del proyecto")
    parser.add_argument(
        "--include-driving-path",
        action="store_true",
        default=None,
        help="Incluir geometrías de rutas en cohortes (drivingPath). Desactivado por defecto para evitar exceder 512 MB."
    )
    args = parser.parse_args()

    execute_pipeline(
        config_path=args.config,
        skip_map=args.skip_map,
        output_dir=args.output_dir,
        data_dir=args.data_dir,
        include_driving_path=args.include_driving_path,
        labels_only=args.labels_only,
        skip_demand=args.skip_demand,
        skip_packaging=args.skip_packaging
    )
