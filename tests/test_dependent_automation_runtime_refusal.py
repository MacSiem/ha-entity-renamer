"""Unsupported Core for a dependent automation reports a typed refusal (QA-05).

On a Core whose native automation projection is not qualified, the validation
worker records ('automation', None, None). Review must refuse with
controlled_automation_scope_unsupported (shown as unsupported_automation_scope)
instead of an integrity ValueError that surfaces as prepare_unavailable.
"""
import ast
import importlib
import os
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
import unittest

component = Path(os.environ.get('RENAMER_COMPONENT_DIR',
    str(Path(__file__).resolve().parents[1] / 'custom_components/ha_entity_renamer')))
source = (component / 'native_template_state_server.py').read_text()
tree = ast.parse(source)
helper = next(node for node in tree.body
              if isinstance(node, ast.FunctionDef) and node.name == '_dependent_automation_runtime_unavailable')
namespace = {}
exec(compile(ast.Module(body=[helper], type_ignores=[]), 'helper', 'exec'), namespace)
unavailable = namespace['_dependent_automation_runtime_unavailable']
seal = 'a' * 64


def receipt(*rows):
    return SimpleNamespace(runtime_expected=tuple(rows))


class DependentAutomationRuntimeRefusal(unittest.TestCase):
    def test_missing_automation_seal_in_controlled_reload_is_unsupported(self):
        for row in (('automation', None, None), ('automation', seal, None), ('automation', None, seal)):
            self.assertTrue(unavailable(receipt(row), True), row)

    def test_present_or_equal_seals_stay_with_the_integrity_check(self):
        self.assertFalse(unavailable(receipt(('automation', seal, 'b' * 64)), True))
        self.assertFalse(unavailable(receipt(('automation', seal, seal)), True))
        self.assertFalse(unavailable(receipt(('script', None, None)), True))
        self.assertFalse(unavailable(receipt(('template', None, None)), True))

    def test_only_controlled_reload_uses_the_typed_refusal(self):
        self.assertFalse(unavailable(receipt(('automation', None, None)), False))

    def test_refusal_precedes_integrity_check_and_maps_to_scope_code(self):
        guard = source.index('_dependent_automation_runtime_unavailable(self.receipt, controlled_reload)')
        refusal = source.index("raise Refused('controlled_automation_scope_unsupported')", guard)
        integrity = source.index('_assert_mixed_state_scope(self.receipt, allow_dependent_only=dependent_only or controlled_reload', guard)
        self.assertLess(refusal, integrity)
        ws = (component / 'websocket_api.py').read_text()
        self.assertRegex(ws, r"'controlled_automation_scope_unsupported':\s*\n\s*\('unsupported_automation_scope'")


if __name__ == '__main__':
    unittest.main()
