"""Native name observation on isolated Core 11.1 and b2 stores."""
from dataclasses import replace
import importlib
import json
import unittest
from unittest.mock import patch

import test_native_input_baseline as fixtures


@unittest.skipUnless(fixtures.HAS_HA, 'native Home Assistant required')
class NativeNameObservationTests(unittest.IsolatedAsyncioTestCase):
    async def test_device_selected_rows_membership_and_method_binding(self):
        from homeassistant.const import __version__
        from homeassistant.helpers import entity_registry as er
        if __version__ not in ('2026.11.1', '2026.12.0b2'):
            self.skipTest('paired Core versions')
        f = fixtures.NativeBaselineTests('test_actual_native_serialization_and_store_full_baseline')
        await f.asyncSetUp()
        self.addAsyncCleanup(f.asyncTearDown)
        nr = importlib.import_module(fixtures.PACKAGE + '.native_registry')
        names = importlib.import_module(fixtures.PACKAGE + '.native_name_observers')
        io = nr.NativeRegistryIO(f.hass)
        before = io.row('device', f.native_device.id)
        after = dict(before, name_by_user='Reviewed name')
        change = nr.PreparedRegistryChange('device', f.native_device.id, json.dumps(before), json.dumps(after))
        observer = names.NativeNameObserver(io)
        change = replace(change, runtime_before_json=observer.capture(change))
        self.assertTrue(observer.verify(change, before))
        # Unrelated selected-device-external row is outside this observation.
        other = f.entity.async_get_or_create('sensor', 'input_boolean', 'unrelated-name-observation', config_entry=f.entry)
        f.entity.async_update_entity(other.entity_id, name='Unrelated')
        self.assertTrue(observer.verify(change, before))
        f.entity.async_update_entity(f.row.entity_id, name='Foreign selected edit')
        with self.assertRaises(ValueError):
            observer.verify(change, before)
        f.entity.async_update_entity(f.row.entity_id, name=None)
        # A newly associated entity must invalidate the captured membership.
        f.entity.async_update_entity(other.entity_id, device_id=f.native_device.id)
        with self.assertRaises(ValueError):
            observer.verify(change, before)
        if __version__ == '2026.12.0b2':
            with patch.object(er, 'async_get_legacy_friendly_name', lambda *_args, **_kw: None):
                with self.assertRaises(ValueError):
                    observer.capture(change)
        with patch('homeassistant.const.__version__', '2026.12.0b3'):
            with self.assertRaises(ValueError):
                observer.capture(change)
