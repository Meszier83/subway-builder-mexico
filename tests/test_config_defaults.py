"""New and existing projects resolve identically in all three entry points."""
import tempfile
import unittest
from pathlib import Path

import yaml

from sb_mexico.pipeline import load_city_config
from sb_mexico.config_defaults import DEFAULT_OD_ALLOCATION
from tools import wizard, poi_studio


class DemandDefaultTests(unittest.TestCase):
    def test_integer_candidate_survives_save_and_all_loaders(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as directory:
            path = Path(directory) / 'city.yaml'
            config = dict(city=dict(code='TST'), macroeconomics=dict(od_allocation='balanced_integer_v1'))
            wizard.save_full_city_data(str(path), config)
            for load in (load_city_config, wizard.load_city_data, poi_studio.load_city_data):
                self.assertEqual(load(str(path))['macroeconomics']['od_allocation'], 'balanced_integer_v1')

    def test_unspecified_modes_are_enabled_without_changing_source_file(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as directory:
            path = Path(directory) / 'city.yaml'
            content = yaml.safe_dump(dict(city=dict(code='TST'), macroeconomics={}))
            path.write_text(content)
            for load in (load_city_config, wizard.load_city_data, poi_studio.load_city_data):
                config = load(str(path))
                self.assertEqual(config['city']['residential_placement'], 'official_blocks')
                self.assertEqual(config['macroeconomics']['residential_employment'], 'census_employed')
                self.assertEqual(config['macroeconomics']['workplace_employment'], 'auto')
                self.assertNotIn('od_allocation', config['macroeconomics'])
                self.assertEqual(config['macroeconomics'].get('od_allocation', DEFAULT_OD_ALLOCATION),
                                 'balanced_integer_v1')
                self.assertNotIn('historical_workplace_transfer', config['macroeconomics'])
            self.assertEqual(path.read_text(), content)

    def test_explicit_legacy_selection_survives_save_and_all_loaders(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as directory:
            path = Path(directory) / 'city.yaml'
            config = dict(city=dict(code='TST', residential_placement='legacy'),
                          macroeconomics=dict(residential_employment='legacy', workplace_employment='legacy',
                                              od_allocation='legacy'))
            wizard.save_full_city_data(str(path), config)
            for load in (load_city_config, wizard.load_city_data, poi_studio.load_city_data):
                actual = load(str(path))
                self.assertEqual(actual['city']['residential_placement'], 'legacy')
                self.assertEqual(actual['macroeconomics']['residential_employment'], 'legacy')
                self.assertEqual(actual['macroeconomics']['workplace_employment'], 'legacy')
                self.assertEqual(actual['macroeconomics']['od_allocation'], 'legacy')

    def test_omitted_engine_defaults_to_v2_even_with_legacy_macroeconomics(self):
        import warnings
        from sb_mexico.config_defaults import apply_demand_defaults, validate_routing_config
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always')
            cfg = apply_demand_defaults({
                'macroeconomics': {
                    'tasa_pea': 0.65,
                    'til_1_state': 0.45,
                    'default_growth_factor': 1.05,
                    'workplace_employment': 'legacy',
                }
            })
        self.assertEqual(cfg['demand']['engine'], 'v2')
        self.assertFalse(any(issubclass(w.category, DeprecationWarning) for w in caught))
        with self.assertWarns(DeprecationWarning):
            legacy = apply_demand_defaults({'demand': {'engine': 'legacy'}})
        self.assertEqual(legacy['demand']['engine'], 'legacy')
        self.assertEqual(validate_routing_config({'routing': {'driving_speed_multiplier': 0.7}}), 0.7)
        for bad in (True, 0.24, 2.51, '0.7', float('nan'), float('inf')):
            with self.assertRaises(ValueError):
                validate_routing_config({'routing': {'driving_speed_multiplier': bad}})
