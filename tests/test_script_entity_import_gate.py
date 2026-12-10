"""Script-scoped native checks refuse by reason on Cores that moved ScriptEntity.

Core 2026.11 moved ScriptEntity to homeassistant.components.script.entity.
The own-ID inventory and the active trace protection are qualified only for
older Cores. Importing the old location first raised ImportError, which the
websocket surfaced as a generic prepare_unavailable. The version gate must run
before that import so the user gets the specific refusal. No write is made.
"""
import importlib
import importlib.util
from pathlib import Path
import sys
from types import ModuleType
import unittest

HAS_HA = importlib.util.find_spec('homeassistant') is not None
COMPONENT = Path(__file__).resolve().parents[1] / 'custom_components/ha_entity_renamer'
PACKAGE = '_script_entity_import_gate'


def package_module(name):
    if PACKAGE not in sys.modules:
        package = ModuleType(PACKAGE)
        package.__path__ = [str(COMPONENT)]
        sys.modules[PACKAGE] = package
    return importlib.import_module(PACKAGE + '.' + name)


@unittest.skipUnless(HAS_HA, 'Home Assistant image required')
class ScriptEntityImportGate(unittest.TestCase):
    def setUp(self):
        self.profile = package_module('core_profile').__version__
        self.Refused = package_module('transaction').Refused

    def test_own_id_sample_refuses_before_importing_script_entity(self):
        if self.profile in ('2025.6.0', '2026.10.2', '2026.10.4'):
            self.skipTest('qualified profile reaches the native checks')
        inventory = package_module('native_own_id_inventory')
        with self.assertRaises(self.Refused) as caught:
            inventory._sample(object(), 'script.a', 'script.b')
        self.assertEqual(caught.exception.args, ('own_id_script_scope_unsupported',))

    def test_trace_protection_refuses_before_importing_script_entity(self):
        if self.profile in ('2025.6.0', '2026.10.4'):
            self.skipTest('qualified profile reaches the native checks')
        protection = package_module('native_active_trace_protection')
        with self.assertRaises(self.Refused) as caught:
            protection.NativeActiveTraceProtection.capture(
                object(), object(), object(), object(), object())
        self.assertEqual(caught.exception.args, ('active_trace_scope_unsupported',))

    def test_script_entity_location_matches_the_gate(self):
        """Pins the reason for the gate: the qualified Cores keep the old path."""
        script = importlib.import_module('homeassistant.components.script')
        if self.profile in ('2025.6.0', '2026.10.2', '2026.10.4'):
            self.assertTrue(hasattr(script, 'ScriptEntity'))
        else:
            self.assertTrue(hasattr(importlib.import_module(
                'homeassistant.components.script.entity'), 'ScriptEntity'))


if __name__ == '__main__':
    unittest.main()
