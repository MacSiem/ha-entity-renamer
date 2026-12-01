"""Ordinary retained review with a real Template consumer and no Powercalc."""
import unittest

import test_native_template_yaml_server as server


@unittest.skipUnless(server.activation.fixture.fixtures.HAS_HA, 'actual pinned HA required')
class NativePlainTemplatePublicTests(unittest.IsolatedAsyncioTestCase):
    with_yaml = True
    asyncSetUp = server.NativeTemplateYAMLServerTests.asyncSetUp
    _before_start = server.NativeTemplateYAMLServerTests._before_start
    _flush_documents = server.NativeTemplateYAMLServerTests._flush_documents
    prepare = server.NativeTemplateYAMLServerTests.prepare
    emit = server.NativeTemplateYAMLServerTests.emit
    _runtime = server.NativeTemplateYAMLServerTests._runtime
    module = server.NativeTemplateYAMLServerTests.module
    data = server.NativeTemplateYAMLServerTests.data
    stimulus = server.NativeTemplateYAMLServerTests.stimulus

    async def test_retained_ordinary_template_apply_and_fresh_inverse(self):
        await self._ordinary_flow()

    async def test_retained_ordinary_template_foreign_device_apply_and_inverse(self):
        await self._ordinary_flow(foreign_device=True)

    async def _ordinary_flow(self, *, foreign_device=False):
        runtime, mapping, uuids, original = await self.data(variant='sensor', foreign_device=foreign_device)
        hass = self.f.hass
        self.assertNotIn('powercalc', hass.config.components)
        old, new = next(iter(mapping.items()))

        async def refresh():
            self.assertTrue(runtime.operation_lock.locked())

        review = await runtime.native_yaml_prepare(hass, mapping, actor_id='ordinary-template-admin',
                                                   guard=lambda: None, refresh=refresh)
        op, fingerprint = review['operation_id'], review['fingerprint']
        retained = runtime.reviews[op].plan
        baseline, composition = runtime.preparations.resolve_composition(retained.native_inputs)
        self.assertIs(type(composition), self.module('native_template_state_composition').TemplateStateComposition)
        self.assertEqual(baseline.receipt.changed_domains, ('template',))
        if foreign_device:
            self.f.device.async_update_device(self.foreign_device.id, name='Foreign after review')
            await self.f.device._store.async_save(self.f.device._data_to_save())
            await hass.async_block_till_done()
        self.assertEqual(review['entity_count'], 1)
        from test_native_template_mixed_yaml_server import native_diagnostics
        with native_diagnostics(self.module):
            try:
                result = await runtime.native_yaml_apply(hass, op, fingerprint, actor_id='ordinary-template-admin',
                                                         guard=lambda: None, refresh=refresh)
            finally:
                record = await runtime.journal.load(op)
                print('ORDINARY_NATIVE_JOURNAL', None if record is None else
                      (record.status, record.reason, record.direction, record.phases), flush=True)
                print('ORDINARY_REGISTRY_POSITION', bool(self.f.entity.async_get(old)),
                      bool(self.f.entity.async_get(new)), flush=True)
        self.assertEqual(result['state'], 'applied', result)
        if foreign_device:
            self.assertEqual(self.f.device.async_get(self.foreign_device.id).name, 'Foreign after review')
        self.assertEqual((await runtime.journal.load(op)).plan, retained)
        self.assertIsNone(self.f.entity.async_get(old))
        self.assertEqual(self.f.entity.async_get(new).id, uuids[old])
        await self.stimulus(7)
        inspected = await runtime.recovery_inspect(hass, op, fingerprint, guard=lambda: None, refresh=refresh)
        self.assertTrue(inspected['eligible'], inspected)
        inverse = await runtime.recovery_restore(hass, op, fingerprint, guard=lambda: None, refresh=refresh)
        self.assertEqual(inverse['state'], 'rolled_back', inverse)
        self.assertEqual(self.f.entity.async_get(old).id, uuids[old])
        self.assertIsNone(self.f.entity.async_get(new))
        self.assertEqual((self.f.root / 'template.yaml').read_bytes(), original)
        await self.stimulus(11)
        if foreign_device:
            self.assertEqual(self.f.device.async_get(self.foreign_device.id).name, 'Foreign after review')
        history = self.module('history_guard').NativeHistoryGuard(
            self.module('recorder_guard').NativeRecorderGuard(hass))
        self.assertTrue(await history.verify(composition.source_history))
        self.assertTrue(await history.verify(composition.consumer_history))
