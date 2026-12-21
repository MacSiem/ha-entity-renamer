"""Synthetic native registry IO, with migration gates remaining independent."""
from core_versions import CORE_12
import importlib
import json
from pathlib import Path
import unittest
from unittest.mock import patch
import test_native_input_baseline as fixtures


@unittest.skipUnless(fixtures.HAS_HA, 'native Home Assistant required')
class RegistrySeamTests(unittest.IsolatedAsyncioTestCase):
    async def test_native_io_update_and_refusals(self):
        from homeassistant.const import __version__
        if __version__ not in ('2026.11.1', '2026.11.3', '2026.12.0b2') + CORE_12:
            self.skipTest('paired Core versions only')
        f = fixtures.NativeBaselineTests('test_actual_native_serialization_and_store_full_baseline')
        await f.asyncSetUp()
        self.addAsyncCleanup(f.asyncTearDown)
        nr = importlib.import_module(fixtures.PACKAGE + '.native_registry')
        io = nr.NativeRegistryIO(f.hass)
        bridge = nr.NativeRegistryBridge(io, None)
        for kind, identity in (('entity', f.row.id), ('device', f.native_device.id)):
            self.assertEqual(io.row(kind, identity), nr._row(io.document(kind), kind, identity))
        self.assertIn(f.row.id, io.device_memberships([f.native_device.id])[f.native_device.id])
        f.entity.async_update_entity(f.row.entity_id, device_id=None)
        before = io.row('entity', f.row.id)
        after = dict(before, entity_id='sensor.renamer_destination_test')
        change = nr.PreparedRegistryChange('entity', f.row.id, json.dumps(before), json.dumps(after))
        bridge._fresh(change, before, lambda: None)
        occupied = f.entity.async_get_or_create('sensor', 'test', 'collision-test', suggested_object_id='renamer_destination_test')
        with self.assertRaisesRegex(nr.RegistryConflict, 'registry_destination_occupied'):
            bridge._fresh(change, before, lambda: None)
        f.entity.async_remove(occupied.entity_id)
        f.entity.async_update_entity(before['entity_id'], name='Changed during await')
        with self.assertRaisesRegex(nr.RegistryConflict, 'registry_revision_changed'):
            bridge._fresh(change, before, lambda: None)
        f.entity.async_update_entity(before['entity_id'], name=before['name'])
        before = io.row('entity', f.row.id)
        after = dict(before, entity_id='sensor.renamer_destination_test')
        change = nr.PreparedRegistryChange('entity', f.row.id, json.dumps(before), json.dumps(after))
        bridge._fresh(change, before, lambda: None)
        stamp = io.mutate(change, after)
        self.assertEqual(json.loads(stamp.before_json), before)
        updated = io.row('entity', f.row.id)
        self.assertEqual(updated['entity_id'], after['entity_id'])
        self.assertEqual({k:v for k,v in updated.items() if k != 'modified_at'}, {k:v for k,v in after.items() if k != 'modified_at'})
        await io.flush('entity')
        raw = Path(f.entity._store.path).read_bytes()
        self.assertEqual(json.loads(raw)['data'], io.document('entity'))
        await io.disk('entity')
        if __version__ in ('2026.12.0b2',) + CORE_12:
            await io.settle()
            from homeassistant.helpers import entity_registry as er
            with patch.object(er.EntityRegistry, 'async_get', lambda *_: None):
                with self.assertRaisesRegex(nr.RegistryConflict, 'b2_registry_runtime_changed'):
                    io.document('entity')
        # A newer beta resolves to the 2026.12.0b3 profile since 5.0.0; a Core
        # below MINIMUM has no profile and is refused.
        with patch('homeassistant.const.__version__', '2025.5.0'):
            with self.assertRaisesRegex(nr.RegistryConflict, 'unsupported_registry_runtime'):
                nr.NativeRegistryIO(f.hass)
