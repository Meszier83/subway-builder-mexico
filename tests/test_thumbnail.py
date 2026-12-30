import gzip
import json
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from sb_mexico.build_delivery import validate_package
from sb_mexico.pipeline import package_demand_outputs
from sb_mexico.thumbnail import (
    THUMBNAIL_HEIGHT,
    THUMBNAIL_WIDTH,
    generate_city_thumbnail,
    render_thumbnail_svg,
    resolve_thumbnail_viewport,
)


class ThumbnailTests(unittest.TestCase):
    def test_viewport_priority_thumbnail_bbox_then_initial_view_then_bbox(self):
        cfg = {
            "bbox": [-87.5, 20.5, -86.5, 21.5],
            "initialViewState": {"longitude": -86.85, "latitude": 21.15, "zoom": 12.0},
            "thumbnailBbox": [-86.95, 21.05, -86.75, 21.25],
        }
        vp_thumb = resolve_thumbnail_viewport(cfg)
        self.assertIsNotNone(vp_thumb)
        self.assertLess(vp_thumb["min_lon"], -86.95)
        self.assertGreater(vp_thumb["max_lon"], -86.75)

        cfg.pop("thumbnailBbox")
        vp_ivs = resolve_thumbnail_viewport(cfg)
        self.assertIsNotNone(vp_ivs)
        self.assertLess(vp_ivs["min_lon"], -86.85)
        self.assertGreater(vp_ivs["max_lon"], -86.85)

        cfg.pop("initialViewState")
        vp_bbox = resolve_thumbnail_viewport(cfg)
        self.assertIsNotNone(vp_bbox)
        self.assertLess(vp_bbox["min_lon"], -87.5)
        self.assertGreater(vp_bbox["max_lon"], -86.5)

        self.assertIsNone(resolve_thumbnail_viewport({}))

    def test_render_thumbnail_svg_layers_and_valid_xml(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = {
                "code": "TST",
                "name": "Test City",
                "bbox": [-87.0, 21.0, -86.7, 21.3],
                "initialViewState": {"longitude": -86.85, "latitude": 21.15, "zoom": 11.5},
            }
            roads = {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "properties": {"roadClass": "highway"},
                        "geometry": {"type": "LineString", "coordinates": [[-86.90, 21.10], [-86.80, 21.20]]},
                    },
                    {
                        "type": "Feature",
                        "properties": {"roadClass": "major"},
                        "geometry": {
                            "type": "MultiLineString",
                            "coordinates": [[[-86.88, 21.12], [-86.82, 21.18]]],
                        },
                    },
                    {
                        "type": "Feature",
                        "properties": {"roadClass": "minor"},
                        "geometry": {"type": "LineString", "coordinates": [[-86.86, 21.14], [-86.84, 21.16]]},
                    },
                    {
                        "type": "Feature",
                        "properties": {"roadClass": "highway"},
                        "geometry": {"type": "LineString", "coordinates": [[-100.0, 10.0], [-99.9, 10.1]]},
                    },
                ],
            }
            runways = {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "properties": {"roadType": "runway"},
                        "geometry": {
                            "type": "Polygon",
                            "coordinates": [[
                                [-86.87, 21.13],
                                [-86.83, 21.13],
                                [-86.83, 21.14],
                                [-86.87, 21.14],
                                [-86.87, 21.13],
                            ]],
                        },
                    }
                ],
            }
            ocean = {
                "bbox": [-87.0, 21.0, -86.7, 21.3],
                "depths": [
                    {
                        "b": [-86.80, 21.10, -86.75, 21.20],
                        "d": -10,
                        "p": [[
                            [-86.80, 21.10],
                            [-86.75, 21.10],
                            [-86.75, 21.20],
                            [-86.80, 21.20],
                            [-86.80, 21.10],
                        ]],
                    }
                ],
            }
            roads_path = root / "roads.geojson"
            runways_path = root / "runways_taxiways.geojson"
            ocean_path = root / "ocean_depth_index.json.gz"
            roads_path.write_text(json.dumps(roads), encoding="utf-8")
            runways_path.write_text(json.dumps(runways), encoding="utf-8")
            with gzip.open(ocean_path, "wt", encoding="utf-8") as stream:
                json.dump(ocean, stream)

            svg_text = render_thumbnail_svg(
                config_data=cfg,
                roads_path=roads_path,
                runways_path=runways_path,
                ocean_path=ocean_path,
            )
            doc = ET.fromstring(svg_text)
            self.assertEqual(doc.attrib["width"], str(THUMBNAIL_WIDTH))
            self.assertEqual(doc.attrib["height"], str(THUMBNAIL_HEIGHT))
            self.assertEqual(doc.attrib["viewBox"], f"0 0 {THUMBNAIL_WIDTH} {THUMBNAIL_HEIGHT}")
            paths = doc.findall("{http://www.w3.org/2000/svg}path")
            # water + runways + minor + major + highway = 5 grouped paths
            self.assertEqual(len(paths), 5)

    def test_generate_thumbnail_handles_missing_optional_assets(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "config.json").write_text(
                json.dumps({"code": "MIN", "bbox": [-87.0, 21.0, -86.8, 21.2]}),
                encoding="utf-8",
            )
            out_svg = generate_city_thumbnail(root)
            self.assertTrue(out_svg.is_file())
            raw = out_svg.read_bytes()
            self.assertFalse(raw.startswith(b"\xef\xbb\xbf"))
            self.assertNotIn(b"\r\n", raw)
            doc = ET.fromstring(raw.decode("utf-8"))
            self.assertEqual(doc.tag, "{http://www.w3.org/2000/svg}svg")

    def test_package_demand_outputs_generates_and_packs_thumbnail_svg(self):
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            code = "CUR"
            points = [{"id": "p1", "location": [-86.85, 21.15], "jobs": 25, "residents": 25, "popIds": ["c1"]}]
            pops = [{
                "id": "c1",
                "size": 25,
                "residenceId": "p1",
                "jobId": "p1",
                "drivingSeconds": 120,
                "drivingDistance": 1200,
            }]
            (out_dir / "config.json").write_text(
                json.dumps({
                    "name": "Cancun Test",
                    "code": code,
                    "bbox": [-87.0, 21.0, -86.7, 21.3],
                    "initialViewState": {"longitude": -86.85, "latitude": 21.15, "zoom": 11.5},
                }),
                encoding="utf-8",
            )
            demand_path = out_dir / "demand_data.json"
            demand_path.write_text(json.dumps({"points": points, "pops": pops}), encoding="utf-8")
            (out_dir / f"{code}.pmtiles").write_bytes(b"pmtiles-fixture")
            (out_dir / "roads.geojson").write_text(
                json.dumps({
                    "type": "FeatureCollection",
                    "features": [{
                        "type": "Feature",
                        "properties": {"roadClass": "major"},
                        "geometry": {"type": "LineString", "coordinates": [[-86.90, 21.12], [-86.80, 21.18]]},
                    }],
                }),
                encoding="utf-8",
            )

            zip_path = Path(package_demand_outputs(str(out_dir), code, str(demand_path), points, pops, 25))
            self.assertTrue(zip_path.is_file())
            self.assertTrue((out_dir / "thumbnail.svg").is_file())

            with zipfile.ZipFile(zip_path) as archive:
                names = set(archive.namelist())
                self.assertIn("thumbnail.svg", names)
                svg_content = archive.read("thumbnail.svg").decode("utf-8")
                doc = ET.fromstring(svg_content)
                self.assertGreaterEqual(len(doc.findall("{http://www.w3.org/2000/svg}path")), 1)

            self.assertEqual(validate_package(zip_path, code), 25)


if __name__ == "__main__":
    unittest.main()
