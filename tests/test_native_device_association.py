"""Actual Core device association compatibility, isolated synthetic devices."""
import importlib
import unittest
import test_native_input_baseline as fixtures


@unittest.skipUnless(fixtures.HAS_HA, 'native Home Assistant required')
class NativeDeviceAssociationTests(unittest.IsolatedAsyncioTestCase):
    async def test_native_singular_and_composite_associations(self):
        import attr
        from homeassistant.const import __version__
        if __version__ not in ('2026.11.1', '2026.12.0b2'):
            self.skipTest('qualified singular and composite Core only')
        f = fixtures.NativeBaselineTests('test_actual_native_serialization_and_store_full_baseline')
        await f.asyncSetUp()
        self.addAsyncCleanup(f.asyncTearDown)
        has_entry = importlib.import_module(fixtures.PACKAGE + '.native_name_observers')._device_has_config_entry
        device = f.native_device
        self.assertTrue(has_entry(device, f.entry.entry_id))
        self.assertFalse(has_entry(device, 'foreign-entry'))
        composite = attr.evolve(device, composite_subentries={
            f.entry.entry_id: {None}, 'another-entry': {None}})
        self.assertTrue(composite.is_composite_device)
        self.assertTrue(has_entry(composite, f.entry.entry_id))
        self.assertTrue(has_entry(composite, 'another-entry'))
        self.assertFalse(has_entry(composite, 'foreign-entry'))

    async def test_unqualified_b2_registry_gate_stays_closed(self):
        from homeassistant.const import __version__
        if __version__ != '2026.12.0b2':
            self.skipTest('b2 gate only')
        f = fixtures.NativeBaselineTests('test_actual_native_serialization_and_store_full_baseline')
        await f.asyncSetUp()
        self.addAsyncCleanup(f.asyncTearDown)
        native = importlib.import_module(fixtures.PACKAGE + '.native_registry')
        io = native.NativeRegistryIO(f.hass)
        with self.assertRaisesRegex(native.RegistryConflict, 'native_registry_settle_unqualified'):
            await io.settle()
