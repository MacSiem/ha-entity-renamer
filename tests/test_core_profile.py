"""Core version profile: qualified, aliased, untested and unsupported releases."""
from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
import types
import unittest

PATH = Path(__file__).resolve().parents[1] / 'custom_components/ha_entity_renamer/core_profile.py'


def load(version):
    const = types.ModuleType('homeassistant.const')
    const.__version__ = version
    sys.modules.setdefault('homeassistant', types.ModuleType('homeassistant'))
    sys.modules['homeassistant.const'] = const
    spec = importlib.util.spec_from_file_location('core_profile_under_test', PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module, const


class CoreProfileTest(unittest.TestCase):
    def test_qualified_release_uses_own_profile(self):
        module, _ = load('2026.11.1')
        self.assertEqual(module.resolve('2026.11.1'), ('2026.11.1', True))
        self.assertEqual(module.__version__, '2026.11.1')
        self.assertTrue(module.status()['core_qualified'])

    def test_aliased_release_is_qualified(self):
        module, _ = load('2026.12.0')
        self.assertEqual(module.resolve('2026.12.0'), ('2026.12.0b3', True))
        self.assertEqual(module.__version__, '2026.12.0b3')

    def test_untested_release_uses_closest_older_profile(self):
        module, _ = load('2026.11.2')
        self.assertEqual(module.resolve('2026.11.2'), ('2026.11.1', False))
        self.assertEqual(module.resolve('2026.12.4'), ('2026.12.3', False))
        self.assertEqual(module.resolve('2026.1.0'), ('2025.6.0', False))
        self.assertEqual(module.resolve('2026.12.0b4'), ('2026.12.0b3', False))
        status = module.status()
        self.assertEqual(status['core_version'], '2026.11.2')
        self.assertFalse(status['core_qualified'])
        self.assertTrue(status['core_supported'])
        self.assertNotIn('2026.12.0b3', status['qualified_versions'])

    def test_patch_releases_with_reviewed_pins_are_qualified(self):
        module, _ = load('2026.11.3')
        self.assertEqual(module.resolve('2026.11.3'), ('2026.11.1', True))
        self.assertEqual(module.resolve('2026.12.3'), ('2026.12.3', True))
        # 2026.12.1 and 2026.12.2 pin byte-identical Core files to 2026.12.0.
        self.assertEqual(module.resolve('2026.12.1'), ('2026.12.0b3', True))
        self.assertEqual(module.resolve('2026.12.2'), ('2026.12.0b3', True))
        status = module.status()
        self.assertTrue(status['core_qualified'])
        self.assertIn('2026.11.3', status['qualified_versions'])
        self.assertIn('2026.12.3', status['qualified_versions'])

    def test_release_pins_swap_only_the_reviewed_file(self):
        module, const = load('2026.11.3')
        path = 'helpers/config_validation.py'
        base, actual = module.RELEASE_PINS['2026.11.3'][path]
        table = {path: base, 'core.py': 'core-digest'}
        self.assertEqual(module.release_pins(table), {path: actual, 'core.py': 'core-digest'})
        self.assertEqual(module.release_pins({path: 'foreign'}), {path: 'foreign'})
        self.assertEqual(table[path], base)
        const.__version__ = '2026.11.1'
        self.assertEqual(module.release_pins(table), table)

    def test_core_123_pins_replace_only_reviewed_2026_12_0_digests(self):
        module, _ = load('2026.12.3')
        path = 'core.py'
        table = {path: module.CORE_120_PINS[path], 'helpers/event.py': 'event-digest'}
        self.assertEqual(module.pins_123(table),
                         {path: module.CORE_123_PINS[path], 'helpers/event.py': 'event-digest'})
        with self.assertRaisesRegex(ValueError, 'core_123_base_pin_mismatch'):
            module.pins_123({path: 'stale'})
        self.assertEqual(set(module.CORE_120_PINS), set(module.CORE_123_PINS))

    def test_beta_sorts_before_release(self):
        module, _ = load('2026.12.0')
        self.assertEqual(module.resolve('2026.12.0b1'), ('2026.11.1', False))

    def test_unsupported_release_keeps_own_string(self):
        for version in ('2025.5.9', '2024.7.0', 'dev', '2026.12.0.dev0'):
            module, _ = load(version)
            self.assertEqual(module.resolve(version), (None, False), version)
            self.assertEqual(module.__version__, version)
            self.assertFalse(module.status()['core_supported'])

    def test_version_is_read_on_every_access(self):
        module, const = load('2026.11.1')
        self.assertEqual(module.__version__, '2026.11.1')
        const.__version__ = '2026.12.0'
        self.assertEqual(module.__version__, '2026.12.0b3')


if __name__ == '__main__':
    unittest.main()
