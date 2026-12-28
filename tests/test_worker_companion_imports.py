"""Companions the isolated checker loads from their files resolve the Core profile."""
from __future__ import annotations

import ast
import importlib.util
from pathlib import Path
import re
import sys
import types
import unittest

PACKAGE = Path(__file__).resolve().parents[1] / 'custom_components/ha_entity_renamer'


def companions():
    """Modules the worker loads with spec_from_file_location (no package)."""
    worker = (PACKAGE / 'yaml_validation_worker.py').read_text()
    names = set(re.findall(r"with_name\('([a-z_]+\.py)'\)", worker))
    return sorted(names - {'core_profile.py', 'yaml_validation_worker.py'})


def stub_core(version):
    const = types.ModuleType('homeassistant.const')
    const.__version__ = version
    sys.modules.setdefault('homeassistant', types.ModuleType('homeassistant'))
    sys.modules['homeassistant.const'] = const


class WorkerCompanionImportTest(unittest.TestCase):
    def test_companions_are_known(self):
        self.assertIn('powercalc_profile_inputs.py', companions())

    def test_core_profile_is_not_imported_relatively_in_companions(self):
        for name in companions():
            tree = ast.parse((PACKAGE / name).read_text())
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.level and node.module == 'core_profile':
                    function = next((f for f in ast.walk(tree)
                                     if isinstance(f, ast.FunctionDef) and f.name == '_core_version'
                                     and f.lineno <= node.lineno <= f.end_lineno), None)
                    self.assertIsNotNone(function, f'{name}:{node.lineno}')

    def test_powercalc_profile_inputs_resolves_profile_without_package(self):
        stub_core('2026.11.3')
        spec = importlib.util.spec_from_file_location(
            '_renamer_profile_inputs', PACKAGE / 'powercalc_profile_inputs.py')
        module = importlib.util.module_from_spec(spec)
        # Same loading as yaml_validation_worker._expected_powercalc_sources.
        sys.modules[spec.name] = module
        self.addCleanup(sys.modules.pop, spec.name, None)
        spec.loader.exec_module(module)
        self.assertFalse(module.__package__)
        self.assertEqual(module._core_version(), '2026.11.1')
        stub_core('2026.11.1')
        self.assertEqual(module._core_version(), '2026.11.1')


if __name__ == '__main__':
    unittest.main()
