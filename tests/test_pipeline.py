import unittest
import os
import tempfile
import yaml
from sb_mexico.pipeline import load_city_config, _dedup_glob

class TestPipeline(unittest.TestCase):
    def test_load_city_config(self):
        sample = {
            "city": {"code": "CUN", "name": "Cancun", "bbox": [-87.0, 21.0, -86.7, 21.3]},
            "macroeconomics": {"tasa_pea": 0.65, "til_1_state": 0.45}
        }
        with tempfile.NamedTemporaryFile(mode='w', suffix='.yaml', delete=False, encoding='utf-8') as f:
            yaml.dump(sample, f)
            tmp_name = f.name
        try:
            cfg = load_city_config(tmp_name)
            self.assertEqual(cfg["city"]["code"], "CUN")
        finally:
            os.remove(tmp_name)

    def test_dedup_glob(self):
        with tempfile.NamedTemporaryFile(suffix='_censo_1.csv', delete=False) as f1:
            pass
        with tempfile.NamedTemporaryFile(suffix='_censo_2.csv', delete=False) as f2:
            pass
        try:
            dir_name = os.path.dirname(f1.name)
            pattern1 = os.path.join(dir_name, "*censo*.csv")
            pattern2 = os.path.join(dir_name, "*_1.csv")
            files = _dedup_glob([pattern1, pattern2])
            f1_count = sum(1 for f in files if os.path.abspath(f) == os.path.abspath(f1.name))
            self.assertEqual(f1_count, 1)
        finally:
            os.remove(f1.name)
            os.remove(f2.name)

    def test_legacy_rejects_non_unit_driving_speed_multiplier(self):
        from sb_mexico.pipeline import execute_pipeline
        with tempfile.NamedTemporaryFile(mode='w', suffix='.yaml', delete=False, encoding='utf-8') as f:
            yaml.safe_dump({
                "city": {"code": "LEG", "name": "LegacyTest", "bbox": [-87.0, 21.0, -86.8, 21.2]},
                "macroeconomics": {},
                "pois": [],
                "demand": {"engine": "legacy"},
                "routing": {"driving_speed_multiplier": 0.75},
            }, f)
            tmp_name = f.name
        try:
            with self.assertRaises(ValueError):
                execute_pipeline(tmp_name, skip_map=True)
        finally:
            os.remove(tmp_name)

    def test_legacy_emits_deprecation_warning_before_execution(self):
        import warnings
        from sb_mexico.config_defaults import apply_demand_defaults
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            cfg = apply_demand_defaults({
                "city": {"code": "LEG", "name": "LegacyWarn", "bbox": [-87.0, 21.0, -86.8, 21.2]},
                "demand": {"engine": "legacy"},
            })
        self.assertEqual(cfg["demand"]["engine"], "legacy")
        self.assertTrue(any(issubclass(w.category, DeprecationWarning) for w in caught))

if __name__ == "__main__":
    unittest.main()
