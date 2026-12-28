"""An explicit native helper worker refusal is a scope refusal, not an outage."""
import ast
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1] / 'custom_components/ha_entity_renamer'
source = (ROOT / 'yaml_validation.py').read_text()
tree = ast.parse(source)
helper = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == '_unsupported_native_helper_runtime')
namespace = {}
exec(compile(ast.Module(body=[helper], type_ignores=[]), '<helper>', 'exec'), namespace)
class HelperRuntimeRefusal(unittest.TestCase):
    def test_only_explicit_worker_refusal_with_helper_is_classified(self):
        f = namespace['_unsupported_native_helper_runtime']
        self.assertTrue(f({'status': 'unsupported_runtime'}, 0, (1,)))
        for result, rc, helpers in (({'status':'unsupported_runtime'}, 1, (1,)), ({'status':'unsupported_runtime'}, 0, ()), ({'status':'checker_failed'}, 0, (1,)), ({'status':'valid'}, 0, (1,))):
            self.assertFalse(f(result, rc, helpers))
    def test_refusal_precedes_general_checker_failure_and_maps_to_existing_scope(self):
        self.assertLess(source.index('if _unsupported_native_helper_runtime(result, process.returncode, native_helpers):'), source.index("if process.returncode or result.get('status') != 'valid':"))
        server = (ROOT / 'native_template_state_server.py').read_text()
        self.assertIn("type(error) is YAMLValidationError and error.args == ('native_helpers_runtime_unsupported',)", server)
        self.assertIn("raise Refused('template_entry_scope_unsupported')", server)
        forward = (ROOT / 'native_template_forward.py').read_text()
        self.assertIn("except YAMLValidationError as error:", forward)
        self.assertIn("if error.args == ('native_helpers_runtime_unsupported',):", forward)
        self.assertIn("raise Refused('template_forward_scope_unsupported')", forward)
if __name__ == '__main__': unittest.main()
