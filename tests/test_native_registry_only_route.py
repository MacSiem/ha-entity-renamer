"""Registry-only rename (no YAML reference) of a device entity, real demo light.

Qualified profiles: Review, Apply and fresh inverse keep the registry UUID and
device. Regression for E6 on Core 2026.12.0: the same rename reached the
isolated validation worker with --template-state-registry-only, which answered
unsupported_runtime, and the user saw the generic "The rename review could not
be verified" error. Core 2026.12.0 and 2026.12.3 are now qualified for it. A
Core release that was never qualified still refuses it by name before staging,
with nothing written.
"""
import unittest
from unittest.mock import patch

import test_native_b3_ordinary_route as b3
import test_native_template_yaml_server as server


@unittest.skipUnless(server.activation.fixture.fixtures.HAS_HA, 'actual pinned HA required')
class RegistryOnlyRoute(unittest.IsolatedAsyncioTestCase):
    with_yaml = True
    asyncSetUp = server.NativeTemplateYAMLServerTests.asyncSetUp
    _flush_documents = server.NativeTemplateYAMLServerTests._flush_documents
    prepare = server.NativeTemplateYAMLServerTests.prepare
    emit = server.NativeTemplateYAMLServerTests.emit
    _runtime = server.NativeTemplateYAMLServerTests._runtime
    module = server.NativeTemplateYAMLServerTests.module
    data = server.NativeTemplateYAMLServerTests.data

    async def _before_start(self, hass, root):
        from homeassistant.const import __version__
        if __version__ in b3.B3_PROFILE:
            return await b3.B3OrdinaryRoute._before_start(self, hass, root)
        return await server.NativeTemplateYAMLServerTests._before_start(self, hass, root)

    qualified = True

    async def test_registry_only_review_apply_fresh_inverse(self):
        await self._registry_only()

    async def test_unqualified_core_refuses_registry_only_by_name(self):
        core_profile = self.module('core_profile')
        actual = core_profile.status()
        self.assertTrue(actual['core_qualified'], actual)
        self.qualified = False
        unqualified = dict(actual, core_qualified=False)
        with patch.object(core_profile, 'status', lambda: unqualified):
            await self._registry_only()

    async def _registry_only(self):
        from homeassistant.config_entries import ConfigEntry, ConfigEntryState
        from homeassistant.const import Platform
        from homeassistant.core import Context
        from types import MappingProxyType
        runtime, _, _, _ = await self.data(variant='sensor')
        hass, root = self.f.hass, self.f.root
        # The actual demo light: a config-entry entity with a device, as in the
        # native E6 matrix (light.bed_light). No YAML uses it: registry-only.
        entry = ConfigEntry(version=1, minor_version=1, domain='demo', title='Demo',
            source='user', unique_id=None, data={}, options={},
            discovery_keys=MappingProxyType({}), subentries_data=[])
        from homeassistant.setup import async_setup_component
        # demo depends on conversation, which reads the exposed-entities store.
        self.assertTrue(await async_setup_component(hass, 'homeassistant', {}))
        with patch('homeassistant.components.demo.COMPONENTS_WITH_CONFIG_ENTRY_DEMO_PLATFORM',
                   [Platform.LIGHT]):
            await hass.config_entries.async_add(entry)
            await hass.async_block_till_done()
        self.assertIs(entry.state, ConfigEntryState.LOADED)
        old, new = 'light.bed_light', 'light.bed_light_registry_only'
        mapping = {old: new}
        row = self.f.entity.async_get(old)
        self.assertIsNotNone(row)
        device = self.f.device.async_get(row.device_id)
        self.assertIsNotNone(device)
        uuids = {old: row.id}
        path = root / 'template.yaml'
        original = path.read_bytes()
        self.assertNotIn(old.encode(), original)
        await hass.async_block_till_done()
        await self._flush_documents()

        async def refresh():
            self.assertTrue(runtime.operation_lock.locked())

        if not self.qualified:
            # A never-qualified Core release: a typed refusal before staging.
            Refused = self.module('transaction').Refused
            registry_before = self.f.entity.async_get(old)
            with self.assertRaises(Refused) as caught:
                await runtime.native_yaml_prepare(hass, mapping, actor_id='registry-only',
                    guard=lambda: None, refresh=refresh)
            self.assertEqual(str(caught.exception), 'template_state_server_registry_only_profile_unqualified')
            self.assertIs(self.f.entity.async_get(old), registry_before)
            self.assertIsNone(self.f.entity.async_get(new))
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(runtime.reviews, {})
            print('REGISTRY_ONLY_EVIDENCE unqualified=refused_before_review', flush=True)
            return
        review = await runtime.native_yaml_prepare(hass, mapping, actor_id='registry-only',
            guard=lambda: None, refresh=refresh)
        operation, fingerprint = review['operation_id'], review['fingerprint']
        plan = runtime.reviews[operation].plan
        baseline, _ = runtime.preparations.resolve_composition(plan.native_inputs)
        self.assertEqual(baseline.receipt.changed_domains, ())
        self.assertEqual(review['entity_count'], 1)
        result = await runtime.native_yaml_apply(hass, operation, fingerprint, actor_id='registry-only',
            guard=lambda: None, refresh=refresh)
        self.assertEqual(result['state'], 'applied', result)
        self.assertIsNone(self.f.entity.async_get(old))
        row = self.f.entity.async_get(new)
        self.assertEqual((row.id, row.device_id), (uuids[old], device.id))
        self.assertEqual(path.read_bytes(), original)
        inspected = await runtime.recovery_inspect(hass, operation, fingerprint,
            guard=lambda: None, refresh=refresh)
        self.assertTrue(inspected['eligible'], inspected)
        restored = await runtime.recovery_restore(hass, operation, fingerprint,
            guard=lambda: None, refresh=refresh)
        self.assertEqual(restored['state'], 'rolled_back', restored)
        row = self.f.entity.async_get(old)
        self.assertEqual((row.id, row.device_id), (uuids[old], device.id))
        self.assertIsNone(self.f.entity.async_get(new))
        self.assertEqual(path.read_bytes(), original)
        print('REGISTRY_ONLY_EVIDENCE apply=applied inspect=eligible inverse=rolled_back', flush=True)


if __name__ == '__main__':
    unittest.main()
