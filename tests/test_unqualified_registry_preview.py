"""An unqualified Core only yields a non-executable live registry preview."""
import importlib.util
from pathlib import Path
from types import SimpleNamespace
import unittest

spec = importlib.util.spec_from_file_location('unqualified_registry_preview',
    Path(__file__).resolve().parents[1] / 'custom_components/ha_entity_renamer/unqualified_registry_preview.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class Registry:
    def __init__(self, rows):
        self.rows = rows

    def async_get(self, key):
        return self.rows.get(key)


class UnqualifiedRegistryPreviewTest(unittest.TestCase):
    def setUp(self):
        self.entity = Registry({'light.bed': SimpleNamespace(entity_id='light.bed', name='Bed')})
        self.device = Registry({'device1': SimpleNamespace(id='device1', name_by_user=None)})
        self.guards = 0

    def guard(self):
        self.guards += 1

    def test_preview_has_no_apply_capability_and_reports_skipped_dependencies(self):
        result = module.preview(self.entity, self.device, {'light.bed': 'light.room'},
            {'light.bed': 'Room'}, {'device1': 'Device'}, self.guard)
        self.assertEqual(result['mode'], 'unqualified_registry_preview')
        self.assertFalse(result['apply_available'])
        self.assertNotIn('operation_id', result)
        self.assertNotIn('fingerprint', result)
        self.assertEqual(result['changes'][0]['fields']['entity_id'],
                         {'before': 'light.bed', 'after': 'light.room'})
        self.assertEqual(result['dependencies']['coverage'][0]['reason'],
                         'unqualified_core_dependency_rewrite_skipped')
        self.assertGreaterEqual(self.guards, 2)
        self.assertEqual(self.entity.rows['light.bed'].name, 'Bed')
        self.assertIsNone(self.device.rows['device1'].name_by_user)

    def test_missing_collision_and_noop_are_refused(self):
        for mapping, names, devices in [({'light.missing': 'light.new'}, {}, {}),
                ({'light.bed': 'light.occupied'}, {}, {}), ({}, {'light.bed': 'Bed'}, {}),
                ({}, {}, {'missing': 'Name'})]:
            self.entity.rows['light.occupied'] = SimpleNamespace(entity_id='light.occupied', name=None)
            with self.subTest(mapping=mapping, names=names, devices=devices):
                with self.assertRaises(ValueError):
                    module.preview(self.entity, self.device, mapping, names, devices, self.guard)

    def test_revoked_authority_prevents_preview(self):
        def revoked():
            raise PermissionError()
        with self.assertRaises(PermissionError):
            module.preview(self.entity, self.device, {'light.bed': 'light.room'}, {}, {}, revoked)


if __name__ == '__main__':
    unittest.main()

class PrepareRouteTest(unittest.TestCase):
    def test_unqualified_route_returns_preview_without_calling_writer(self):
        import asyncio
        import sys
        import types
        from unittest.mock import MagicMock, patch
        from test_device_info_readd import _fake_core
        entities = Registry({'light.bed': SimpleNamespace(id='stable-uuid', entity_id='light.bed', name=None)})
        devices = Registry({})
        modules = _fake_core('2026.10.0', devices, entities)
        components = types.ModuleType('homeassistant.components')
        ws = types.ModuleType('homeassistant.components.websocket_api')
        core = types.ModuleType('homeassistant.core')
        ws.websocket_command = lambda schema: lambda f: f
        ws.require_admin = ws.async_response = core.callback = lambda f: f
        components.websocket_api = ws
        modules.update({'voluptuous': MagicMock(), 'homeassistant.components': components,
                        'homeassistant.components.websocket_api': ws, 'homeassistant.core': core})
        saved = {k: v for k, v in sys.modules.items() if k.startswith('custom_components.ha_entity_renamer')}
        try:
            for key in saved:
                del sys.modules[key]
            with patch.dict(sys.modules, modules):
                import custom_components.ha_entity_renamer as backend
                from custom_components.ha_entity_renamer import websocket_api as api
                async def empty_active():
                    return ()
                async def empty_all():
                    return {}
                runtime = backend.Runtime('fixture', SimpleNamespace(active=empty_active), object())
                runtime.unqualified_journal = SimpleNamespace(all=empty_all)
                runtime.unqualified_ready = True
                runtime.loaded, runtime.unloading = True, False
                runtime.native_yaml_prepare = MagicMock(side_effect=AssertionError('writer route reached'))
                hass = SimpleNamespace(data={backend.DATA_RUNTIME: runtime}, loop=SimpleNamespace(time=lambda: 0))
                replies = []
                connection = SimpleNamespace(user=SimpleNamespace(id='admin'),
                    send_result=lambda _, value: replies.append(value),
                    send_error=lambda _, code, message: self.fail((code, message)))
                async def refresh():
                    pass
                with patch.object(api, '_recovery_authority', return_value=(lambda: None, refresh)):
                    asyncio.run(api.ws_prepare(hass, connection, {'id': 1, 'entities': [
                        {'entity_id': 'light.bed', 'new_entity_id': 'light.room'}]}))
                self.assertEqual(replies[0]['mode'], 'unqualified_registry')
                self.assertTrue(replies[0]['apply_available'])
                self.assertTrue(replies[0]['confirmation_required'])
                runtime.native_yaml_prepare.assert_not_called()
        finally:
            for key in list(sys.modules):
                if key.startswith('custom_components.ha_entity_renamer'):
                    del sys.modules[key]
            sys.modules.update(saved)
