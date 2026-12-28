"""The per-item fence yields to native events and observes drift afterwards."""
import ast
import asyncio
from pathlib import Path
import unittest

# Isolate this dependency-free helper without importing the Home Assistant stack.
tree = ast.parse((Path(__file__).resolve().parents[1] / 'custom_components/ha_entity_renamer/native_template_state_server.py').read_text())
helper = next(node for node in tree.body if isinstance(node, ast.AsyncFunctionDef) and node.name == '_cooperative_scope')
namespace = {'asyncio': asyncio}
exec(compile(ast.Module(body=[helper], type_ignores=[]), '<cooperative_scope>', 'exec'), namespace)

class CooperativeScopeTests(unittest.IsolatedAsyncioTestCase):
    async def test_event_runs_before_fence_and_drift_refuses(self):
        state = []
        asyncio.get_running_loop().call_soon(state.append, 'foreign change')
        def guard():
            if state:
                raise ValueError('foreign drift')
        with self.assertRaisesRegex(ValueError, 'foreign drift'):
            await namespace['_cooperative_scope'](guard)
        self.assertEqual(state, ['foreign change'])
