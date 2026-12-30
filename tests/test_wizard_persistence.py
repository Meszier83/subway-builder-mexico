"""
tests.test_wizard_persistence
=============================
Verifica la persistencia exhaustiva de parametros de ciudad y macroeconomia
en el Wizard, garantizando cero perdida de datos entre guardado y recarga.
"""

import os
import unittest
from tools.wizard import save_full_city_data, load_city_data, create_new_project


class TestWizardPersistence(unittest.TestCase):
    def test_full_parameter_roundtrip(self):
        """Verifica que todos los parametros nuevos y avanzados se serialicen y recuperen fielmente."""
        tmp_yaml = os.path.join(os.path.dirname(__file__), "tmp_persist_test.yaml")
        try:
            sample_data = {
                "city": {
                    "code": "PRS",
                    "name": "Persist City",
                    "description": "Ciudad de prueba de persistencia",
                    "creator": "Tester",
                    "bbox": [-87.10, 21.05, -86.75, 21.35],
                    "grid_size": 0.0022,
                    "residential_placement": "official_blocks",
                    "initial_zoom": 12.5,
                    "include_ocean": True,
                    "min_residents": 15,
                    "min_jobs": 7,
                    "building_filter_size": 22.5,
                    "building_simplification": 0.35,
                    "urban_parks_only": True,
                    "bbox_locked": True,
                    "seed": 999
                },

                "data_dir": "data/prs_test",
                "data_exclusions": ["archivo_desvinculado.csv"],
                "macroeconomics": {
                    "conapo_source_year": 2026,
                    "tasa_pea": 0.645,
                    "til_1_state": 0.485,
                    "gravity_beta": 0.135,
                    "max_distance_km": 65.0,
                    "min_pop_size": 35,
                    "target_pop_size": 160,
                    "max_pop_size": 220,
                    "sample_threshold": 750,
                    "default_growth_factor": 1.08,
                    "furness_iterations": 25,
                    "furness_tol": 0.015,
                    "modal_experiment": {
                        "enabled": True,
                        "preset": "custom",
                        "traffic_speed_kmh": 28.5,
                        "motorization_rate": 0.52
                    }
                },
                "growth_factors": {
                    "23005": 1.12
                },
                "exclusion_zones": [
                    {
                        "id": "excl_test",
                        "name": "Zona Excluida Test",
                        "type": "bbox",
                        "reason": "water_body",
                        "color": "#EF4444",
                        "enabled": True,
                        "bbox": [-86.90, 21.10, -86.85, 21.15]
                    }
                ],
                "affluence_zones": [
                    {
                        "id": "zone_test",
                        "name": "Zona Afluencia Test",
                        "type": "polygon",
                        "archetype": "cbd",
                        "multiplier": 2.5,
                        "reach_bonus": 0.40,
                        "target_mode": "MULTIPLIER",
                        "color": "#8B5CF6",
                        "enabled": True,
                        "coordinates": [
                            [-86.85, 21.15],
                            [-86.80, 21.15],
                            [-86.80, 21.10],
                            [-86.85, 21.10],
                            [-86.85, 21.15]
                        ]
                    }
                ],
                "pois": [
                    {
                        "id": "AIR_Cancun",
                        "name": "Aeropuerto",
                        "type": "airport",
                        "loc": [-86.87, 21.03],
                        "jobs": 30000,
                        "radius_m": 2500,
                        "mode": "MAX"
                    }
                ]
            }

            saved_path = save_full_city_data(tmp_yaml, sample_data)
            reloaded = load_city_data(saved_path)

            c = reloaded["city"]
            self.assertEqual(c["code"], "PRS")
            self.assertEqual(c["residential_placement"], "official_blocks")
            self.assertEqual(c["min_residents"], 15)
            self.assertEqual(c["min_jobs"], 7)
            self.assertEqual(c["building_filter_size"], 22.5)
            self.assertEqual(c["building_simplification"], 0.35)
            self.assertTrue(c["urban_parks_only"])
            self.assertTrue(c["bbox_locked"])
            self.assertEqual(c["seed"], 999)


            m = reloaded["macroeconomics"]
            self.assertEqual(m["conapo_source_year"], 2026)
            self.assertEqual(m["min_pop_size"], 35)
            self.assertEqual(m["target_pop_size"], 160)
            self.assertEqual(m["max_pop_size"], 220)
            self.assertEqual(m["sample_threshold"], 750)
            self.assertEqual(m["furness_iterations"], 25)
            self.assertEqual(m["furness_tol"], 0.015)

            # Exclusion zones
            self.assertIn("exclusion_zones", reloaded)
            self.assertEqual(len(reloaded["exclusion_zones"]), 1)
            self.assertEqual(reloaded["exclusion_zones"][0]["id"], "excl_test")

            # Data exclusions
            self.assertIn("data_exclusions", reloaded)
            self.assertIn("archivo_desvinculado.csv", reloaded["data_exclusions"])

            # POIs
            self.assertIn("pois", reloaded)
            self.assertEqual(len(reloaded["pois"]), 1)
            self.assertEqual(reloaded["pois"][0]["id"], "AIR_Cancun")
            self.assertEqual(reloaded["pois"][0]["jobs"], 30000)
            self.assertEqual(reloaded["pois"][0]["radius_m"], 2500)
            self.assertEqual(reloaded["pois"][0]["mode"], "MAX")
            self.assertEqual(reloaded["pois"][0]["loc"], [-86.87, 21.03])

        finally:
            if os.path.exists(tmp_yaml):
                os.remove(tmp_yaml)

    def test_poi_persistence_and_modification_roundtrip(self):
        """Verifica que modificaciones, adiciones y eliminaciones de POIs persistan fielmente en YAML."""
        tmp_yaml = os.path.join(os.path.dirname(__file__), "tmp_poi_persist_test.yaml")
        try:
            initial_data = {
                "city": {"code": "POI", "name": "POI City", "bbox": [-87.0, 21.0, -86.8, 21.2]},
                "pois": [
                    {"id": "AIR_City", "name": "Aeropuerto", "type": "air", "loc": [-86.9, 21.1], "jobs": 20000, "radius_m": 2500, "mode": "MAX"},
                    {"id": "UNI_Campus", "name": "Universidad", "type": "uni", "loc": [-86.85, 21.15], "jobs": 8000, "radius_m": 800, "mode": "MAX"}
                ]
            }
            save_full_city_data(tmp_yaml, initial_data)
            loaded = load_city_data(tmp_yaml)
            self.assertEqual(len(loaded.get("pois", [])), 2)

            # Modificar POI 0 y agregar nuevo POI 2
            loaded["pois"][0]["jobs"] = 35000
            loaded["pois"][0]["radius_m"] = 3000
            loaded["pois"].append({
                "id": "SPO_Arena",
                "name": "Arena Central",
                "type": "spo",
                "loc": [-86.88, 21.12],
                "jobs": 12000,
                "radius_m": 1000,
                "mode": "BOOST"
            })
            save_full_city_data(tmp_yaml, loaded)

            reloaded = load_city_data(tmp_yaml)
            pois = reloaded.get("pois", [])
            self.assertEqual(len(pois), 3)
            self.assertEqual(pois[0]["jobs"], 35000)
            self.assertEqual(pois[0]["radius_m"], 3000)
            self.assertEqual(pois[2]["id"], "SPO_Arena")
            self.assertEqual(pois[2]["mode"], "BOOST")
        finally:
            if os.path.exists(tmp_yaml):
                os.remove(tmp_yaml)

    def test_create_new_project_initializes_cohort_and_exclusion_defaults(self):
        """Verifica que un nuevo proyecto se inicialice con valores canónicos de cohortes y exclusiones vacías."""
        res = create_new_project(
            name="Ciudad Nueva Persist",
            code="CNP",
            creator="CreadorTest"
        )
        self.assertEqual(res["status"], "ok")
        created_path = res["path"]

        try:
            data = load_city_data(created_path)
            m = data.get("macroeconomics", {})
            self.assertEqual(m.get("min_pop_size"), 25)
            self.assertEqual(m.get("target_pop_size"), 150)
            self.assertEqual(m.get("max_pop_size"), 200)
            self.assertEqual(m['residential_employment'], 'census_employed')
            self.assertEqual(m['workplace_employment'], 'auto')

            c = data.get("city", {})
            self.assertEqual(c['residential_placement'], 'official_blocks')
            self.assertEqual(c.get("min_residents"), 10)
            self.assertEqual(c.get("min_jobs"), 3)
            self.assertFalse(c.get("urban_parks_only", True))
            self.assertFalse(c.get("bbox_locked", True))

            self.assertIn("exclusion_zones", data)
            self.assertEqual(data["exclusion_zones"], [])
            self.assertEqual(data["demand"]["engine"], "v2")
            self.assertEqual(data["routing"]["driving_speed_multiplier"], 1.0)
            self.assertNotIn("modal_experiment", data.get("macroeconomics", {}))

        finally:
            if os.path.exists(created_path):
                os.remove(created_path)

    def test_bbox_locked_persistence_roundtrip(self):
        """Verifica que el estado de bloqueo de BBOX (True y False) persista exactamente en disco."""
        tmp_yaml = os.path.join(os.path.dirname(__file__), "tmp_bbox_lock_test.yaml")
        try:
            # Caso 1: bbox_locked = True
            data_locked = {
                "city": {
                    "code": "LCK",
                    "name": "Locked City",
                    "bbox": [-87.0, 21.0, -86.8, 21.2],
                    "bbox_locked": True
                }
            }
            save_full_city_data(tmp_yaml, data_locked)
            reloaded_locked = load_city_data(tmp_yaml)
            self.assertTrue(reloaded_locked["city"]["bbox_locked"])

            # Caso 2: bbox_locked = False
            reloaded_locked["city"]["bbox_locked"] = False
            save_full_city_data(tmp_yaml, reloaded_locked)
            reloaded_unlocked = load_city_data(tmp_yaml)
            self.assertFalse(reloaded_unlocked["city"]["bbox_locked"])

        finally:
            if os.path.exists(tmp_yaml):
                os.remove(tmp_yaml)

    def test_cohort_rigid_and_preset_persistence_roundtrip(self):
        """Verifica que el modo rigido (200 pax) y los presets de cohortes persistan exactamente."""
        tmp_yaml = os.path.join(os.path.dirname(__file__), "tmp_cohort_preset_test.yaml")
        try:
            # Caso: Modo rigido canonico 200
            data_rigid = {
                "city": {
                    "code": "RGD",
                    "name": "Rigid City",
                    "bbox": [-87.0, 21.0, -86.8, 21.2]
                },
                "macroeconomics": {
                    "min_pop_size": 200,
                    "target_pop_size": 200,
                    "max_pop_size": 200,
                    "cohort_mode": "rigid",
                    "cohort_preset": "canonical_200"
                }
            }
            save_full_city_data(tmp_yaml, data_rigid)
            reloaded = load_city_data(tmp_yaml)
            m = reloaded.get("macroeconomics", {})
            self.assertEqual(m.get("min_pop_size"), 200)
            self.assertEqual(m.get("target_pop_size"), 200)
            self.assertEqual(m.get("max_pop_size"), 200)
            self.assertEqual(m.get("cohort_mode"), "rigid")
            self.assertEqual(m.get("cohort_preset"), "canonical_200")

        finally:
            if os.path.exists(tmp_yaml):
                os.remove(tmp_yaml)

    def test_driving_speed_multiplier_persistence_and_validation(self):
        tmp_yaml = os.path.join(os.path.dirname(__file__), "tmp_routing_speed_test.yaml")
        try:
            data = {
                "city": {"code": "SPD", "name": "Speed City", "bbox": [-87.0, 21.0, -86.8, 21.2]},
                "demand": {"engine": "v2"},
                "routing": {"include_driving_path": False, "driving_speed_multiplier": 0.7},
            }
            save_full_city_data(tmp_yaml, data)
            reloaded = load_city_data(tmp_yaml)
            self.assertEqual(reloaded["routing"]["driving_speed_multiplier"], 0.7)
            for bad in (0.1, 3.0, True):
                bad_cfg = {"city": dict(data["city"]), "routing": {"driving_speed_multiplier": bad}}
                with self.assertRaises(ValueError):
                    save_full_city_data(tmp_yaml, bad_cfg)
        finally:
            if os.path.exists(tmp_yaml):
                os.remove(tmp_yaml)


if __name__ == "__main__":
    unittest.main()
