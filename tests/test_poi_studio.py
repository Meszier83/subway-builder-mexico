"""
Pruebas unitarias para tools/poi_studio.py
==========================================
Verifica el escaneo de ciudades, la carga y validación de YAML y la serialización de POIs.
"""

import os
import tempfile
import unittest
import yaml
from tools.poi_studio import get_available_cities, load_city_data, save_city_pois

class TestPoiStudio(unittest.TestCase):
    def _create_synthetic_city(self, root_dir):
        """Crea un proyecto sintético aislado para no depender de datos locales gitignored."""
        from pathlib import Path
        import pandas as pd

        root = Path(root_dir)
        cities_dir = root / "cities"
        data_dir = root / "data" / "fixture_city"
        cities_dir.mkdir(parents=True, exist_ok=True)
        data_dir.mkdir(parents=True, exist_ok=True)

        pois = [
            {"id": "AIR_Test", "loc": [-86.874, 21.036], "jobs": 32000, "radius_m": 2500, "mode": "MAX"},
            {"id": "UNI_Test", "loc": [-86.820, 21.190], "jobs": 4500, "radius_m": 800, "mode": "BOOST"},
            {"id": "MED_Test", "loc": [-86.835, 21.155], "jobs": 3500, "radius_m": 600, "mode": "MAX"},
            {"id": "SPO_Test", "loc": [-86.845, 21.145], "jobs": 5000, "radius_m": 800, "mode": "MAX"},
            {"id": "TOU_Test", "loc": [-86.780, 21.120], "jobs": 6000, "radius_m": 700, "mode": "MAX"},
        ]
        cfg = {
            "city": {
                "code": "FIX",
                "name": "Fixture City",
                "bbox": [-87.0, 21.0, -86.7, 21.4],
                "residential_placement": "legacy",
            },
            "data_dir": str(data_dir),
            "demand": {"engine": "legacy"},
            "macroeconomics": {
                "tasa_pea": 0.65,
                "til_1_state": 0.45,
                "residential_employment": "legacy",
                "workplace_employment": "legacy",
            },
            "pois": pois,
        }
        city_path = cities_dir / "fixture_city.yaml"
        city_path.write_text(yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8")

        # Microdatos sintéticos CPV + DENUE enlazados por municipio/AGEB/manzana
        denue_rows = []
        cpv_rows = []
        for idx in range(30):
            lon = -86.90 + (idx % 6) * 0.02
            lat = 21.10 + (idx // 6) * 0.02
            mza = idx + 1
            denue_rows.append({
                "id": idx + 1,
                "cve_ent": 23,
                "cve_mun": 5,
                "ageb": "001A",
                "manzana": mza,
                "longitud": lon,
                "latitud": lat,
                "per_ocu": "51 a 100 personas",
            })
            cpv_rows.append({
                "ENTIDAD": 23,
                "MUN": 5,
                "LOC": "0001",
                "AGEB": "001A",
                "MZA": mza,
                "POBTOT": 500,
                "P_15YMAS": 380,
            })
        pd.DataFrame(denue_rows).to_csv(data_dir / "denue.csv", index=False)
        pd.DataFrame(cpv_rows).to_csv(data_dir / "RESAGEBURB_fixture.csv", index=False)
        return root, cities_dir, city_path

    def test_get_available_cities(self):
        from unittest.mock import patch
        from tools import poi_studio
        with tempfile.TemporaryDirectory() as tmp:
            root, cities_dir, _ = self._create_synthetic_city(tmp)
            with patch.object(poi_studio, "ROOT_DIR", str(root)), \
                 patch.object(poi_studio, "CITIES_DIR", str(cities_dir)):
                cities = get_available_cities()
        self.assertIsInstance(cities, list)
        self.assertEqual([c["code"] for c in cities], ["FIX"])

    def test_load_city_data(self):
        from unittest.mock import patch
        from tools import poi_studio
        with tempfile.TemporaryDirectory() as tmp:
            root, cities_dir, city_path = self._create_synthetic_city(tmp)
            with patch.object(poi_studio, "ROOT_DIR", str(root)), \
                 patch.object(poi_studio, "CITIES_DIR", str(cities_dir)):
                data = load_city_data(str(city_path))
        self.assertIn("city", data)
        self.assertIn("macroeconomics", data)
        self.assertIn("pois", data)
        self.assertGreaterEqual(len(data["pois"]), 5)

    def test_save_and_reload_pois(self):
        from unittest.mock import patch
        from tools import poi_studio
        with tempfile.TemporaryDirectory() as tmp:
            root, cities_dir, city_path = self._create_synthetic_city(tmp)
            with patch.object(poi_studio, "ROOT_DIR", str(root)), \
                 patch.object(poi_studio, "CITIES_DIR", str(cities_dir)):
                data = load_city_data(str(city_path))
                new_test_pois = [
                    {
                        "id": "AIR_Test_Airport",
                        "loc": [-86.874, 21.036],
                        "jobs": 35000,
                        "radius_m": 2500,
                        "mode": "MAX"
                    },
                    {
                        "id": "MED_Test_Hospital",
                        "loc": [-86.820, 21.160],
                        "jobs": 6000,
                        "radius_m": 700,
                        "mode": "BOOST"
                    }
                ]

                save_city_pois(str(city_path), new_test_pois)
                reloaded = load_city_data(str(city_path))
            self.assertEqual(len(reloaded["pois"]), 2)
            self.assertEqual(reloaded["pois"][0]["id"], "AIR_Test_Airport")
            self.assertEqual(reloaded["pois"][0]["jobs"], 35000)
            self.assertEqual(reloaded["pois"][1]["id"], "MED_Test_Hospital")
            self.assertEqual(reloaded["city"]["code"], data["city"]["code"])

    def test_path_traversal_security(self):
        with self.assertRaises(PermissionError):
            load_city_data("../../../etc/shadow.yaml")
        with self.assertRaises(PermissionError):
            load_city_data("cities/../../../windows/system32/cmd.exe")

    def test_load_demand_sample_strict_bbox(self):
        """Verifica que load_demand_sample recorte estrictamente al BBOX sin márgenes externos."""
        from tools.poi_studio import load_demand_sample
        import json

        # Simular demand_data.json con puntos dentro y fuera del BBOX
        test_dist_dir = os.path.join(os.path.dirname(__file__), "..", "dist", "test_bbox_city")
        os.makedirs(test_dist_dir, exist_ok=True)
        demand_json_path = os.path.join(test_dist_dir, "demand_data.json")

        sample_data = {
            "points": [
                {"id": "inside", "location": [-86.85, 21.15], "jobs": 100, "residents": 50},
                {"id": "outside_north", "location": [-86.85, 21.60], "jobs": 200, "residents": 0},
                {"id": "outside_south", "location": [-86.85, 20.60], "jobs": 300, "residents": 0},
            ]
        }
        with open(demand_json_path, "w", encoding="utf-8") as f:
            json.dump(sample_data, f)

        try:
            bbox = [-87.0, 21.0, -86.7, 21.4]
            pts = load_demand_sample(bbox, city_file="cities/test_bbox_city.yaml")
            self.assertEqual(len(pts), 1)
            self.assertEqual(pts[0]["id"], "inside")
        finally:
            if os.path.exists(demand_json_path):
                os.remove(demand_json_path)
            if os.path.exists(test_dist_dir):
                os.rmdir(test_dist_dir)

    def test_load_demand_sample_excludes_custom_pois(self):
        """Verifica que load_demand_sample nunca incluya POIs manuales o especiales en los puntos de referencia."""
        from tools.poi_studio import load_demand_sample
        import json

        test_dist_dir = os.path.join(os.path.dirname(__file__), "..", "dist", "test_poi_city")
        os.makedirs(test_dist_dir, exist_ok=True)
        demand_json_path = os.path.join(test_dist_dir, "demand_data.json")

        sample_data = {
            "points": [
                {"id": "dp_0001", "location": [-86.85, 21.15], "jobs": 150, "residents": 300},
                {"id": "AIR_Cancún", "location": [-86.87, 21.04], "jobs": 8542, "residents": 0, "is_special": True},
                {"id": "UNI_Caribe", "location": [-86.82, 21.20], "jobs": 4500, "residents": 0, "is_special": True},
                {"id": "TOU_Plaza", "location": [-86.80, 21.12], "jobs": 2000, "residents": 0},
            ]
        }
        with open(demand_json_path, "w", encoding="utf-8") as f:
            json.dump(sample_data, f)

        try:
            bbox = [-87.0, 21.0, -86.7, 21.4]
            pts = load_demand_sample(bbox, city_file="cities/test_poi_city.yaml")
            ids = [p["id"] for p in pts]
            self.assertIn("dp_0001", ids)
            self.assertNotIn("AIR_Cancún", ids)
            self.assertNotIn("UNI_Caribe", ids)
            self.assertNotIn("TOU_Plaza", ids)
            for p in pts:
                self.assertFalse(p.get("is_special", False))
                self.assertNotEqual(p.get("jobs"), 8542)
        finally:
            if os.path.exists(demand_json_path):
                os.remove(demand_json_path)
            if os.path.exists(test_dist_dir):
                os.rmdir(test_dist_dir)

    def test_load_demand_sample_from_raw_inegi_excludes_declared_pois(self):
        """Verifica que la densidad generada desde INEGI sintético nunca incluya POIs declarados."""
        from unittest.mock import patch
        from tools import poi_studio

        with tempfile.TemporaryDirectory() as tmp:
            root, cities_dir, city_path = self._create_synthetic_city(tmp)
            with patch.object(poi_studio, "ROOT_DIR", str(root)), \
                 patch.object(poi_studio, "CITIES_DIR", str(cities_dir)):
                cdata = load_city_data(str(city_path))
                declared_pois = {p["id"] for p in cdata.get("pois", [])}
                pts = poi_studio.load_demand_sample(city_file=str(city_path))

        self.assertGreater(len(pts), 0)
        for p in pts:
            self.assertNotIn(p["id"], declared_pois)
            self.assertFalse(p.get("is_special", False))
            self.assertFalse(any(p["id"].startswith(pref) for pref in ("AIR_", "UNI_", "TOU_", "MED_", "SPO_", "TRA_")))

        total_jobs = sum(p["jobs"] for p in pts)
        total_residents = sum(p["residents"] for p in pts)
        self.assertGreater(total_jobs, 0)
        self.assertGreater(total_residents, 0)

    def test_load_city_data_affluence_zones(self):
        """Verifica que load_city_data cargue las zonas de afluencia activas."""
        target_file = "cities/_template.yaml"
        cdata = load_city_data(target_file)
        self.assertIn("affluence_zones", cdata)
        self.assertIsInstance(cdata["affluence_zones"], list)
        self.assertGreaterEqual(len(cdata["affluence_zones"]), 1)
        z = cdata["affluence_zones"][0]
        self.assertIn("coordinates", z)
        self.assertIn("multiplier", z)

    def test_save_city_data_preserves_affluence_zones(self):
        """Verifica que save_city_data conserve intacto el bloque de affluence_zones."""
        from tools.poi_studio import save_city_data
        target_file = "cities/_template.yaml"
        data = load_city_data(target_file)
        tmp_path = os.path.join(os.path.dirname(__file__), "tmp_test_affluence.yaml")

        with open(tmp_path, "w", encoding="utf-8") as f:
            yaml.safe_dump(data, f)

        try:
            new_pois = [
                {
                    "id": "AIR_Cancun_Test",
                    "loc": [-86.87, 21.04],
                    "jobs": 12000,
                    "radius_m": 2500,
                    "mode": "MAX"
                }
            ]
            save_city_data(tmp_path, new_pois=new_pois)
            reloaded = load_city_data(tmp_path)
            self.assertIn("affluence_zones", reloaded)
            self.assertEqual(len(reloaded["affluence_zones"]), len(data["affluence_zones"]))
            self.assertEqual(reloaded["affluence_zones"][0]["id"], data["affluence_zones"][0]["id"])
        finally:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)

    def test_census_preview_keeps_diagnostics_without_copying_them_per_point(self):
        from pathlib import Path
        from unittest.mock import patch
        import copy
        import pandas as pd
        from tools import poi_studio

        class CensusReport(dict):
            copies = 0

            def __deepcopy__(self, memo):
                type(self).copies += 1
                return copy.deepcopy(dict(self), memo)

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            data = root / 'data' / 'fixture'
            data.mkdir(parents=True)
            (data / 'censo.csv').write_text('lon,lat,pobtot\n', encoding='utf-8')
            config = root / 'fixture.yaml'
            config.write_text(yaml.safe_dump(dict(
                city=dict(code='TST', name='Test', bbox=[-87, 20, -86, 22], residential_placement='legacy'),
                data_dir=str(data), macroeconomics=dict(til_1_state=.455,
                    residential_employment='legacy', workplace_employment='legacy'))), encoding='utf-8')
            frame = pd.DataFrame([dict(lon=-86.8, lat=21.1, pobtot_adj=i + .5)
                                  for i in range(40)], index=range(100, 140))
            report = CensusReport(records=[dict(block=i, population=i + .5) for i in range(40)])
            frame.attrs['residential_placement'] = report
            diagnostics = {}
            with patch.object(poi_studio, 'ROOT_DIR', str(root)), \
                 patch('sb_mexico.inegi.load_cpv_demography', return_value=frame):
                points = poi_studio.load_demand_sample(city_file=str(config), diagnostics=diagnostics)
            self.assertEqual(len(points), 40)
            self.assertEqual([p['id'] for p in points], [f'ref_residential_{i}' for i in range(40)])
            self.assertEqual([p['residents'] for p in points], [i + .5 for i in range(40)])
            self.assertTrue(all(p['location'] == [-86.8, 21.1] and p['jobs'] == 0 for p in points))
            self.assertTrue(all('employed_residents' not in p for p in points))
            self.assertEqual(diagnostics['residential_placement'], report)
            self.assertLess(CensusReport.copies, 5)

    def test_load_demand_sample_applies_economic_calibration(self):
        """Use isolated source data: no mutable local city or stale density cache."""
        from pathlib import Path
        from unittest.mock import patch
        import json
        import pandas as pd
        from tools import poi_studio
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            data = root / 'data' / 'fixture'
            data.mkdir(parents=True)
            config = root / 'fixture.yaml'
            config.write_text(yaml.safe_dump(dict(
                city=dict(code='TST', name='Test', bbox=[-87, 20, -86, 22], residential_placement='legacy'),
                data_dir=str(data), macroeconomics=dict(til_1_state=.455, residential_employment='legacy', workplace_employment='legacy'))))
            pd.DataFrame([dict(id=index, cve_ent=23, cve_mun=5, ageb='001A', manzana=1,
                               longitud=-86.8, latitud=21.1, per_ocu='51 a 100 personas')
                          for index in range(10)]).to_csv(data / 'denue.csv', index=False)
            with patch.object(poi_studio, 'ROOT_DIR', str(root)):
                points = poi_studio.load_demand_sample(city_file=str(config))
            total_calibrated = sum(point['jobs'] for point in points)
            total_raw = sum(point['raw_jobs'] for point in points)
            # Canonical DENUE estimate is 71.41 jobs for this stratum.
            self.assertEqual(total_raw, 714)
            self.assertEqual(total_calibrated, 1039)
            self.assertAlmostEqual(total_calibrated / total_raw, 1.455, delta=.002)
            cache = json.loads((data / '.density_cache.json').read_text())
            self.assertEqual(cache['version'], 3)
            self.assertEqual(len(cache['key']), 64)
            self.assertIn('raw_jobs', cache['points'][0])


if __name__ == "__main__":
    unittest.main()
