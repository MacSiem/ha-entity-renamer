"""Exercise the normal prepared Review and fresh inverse on pinned b3."""
import unittest
import test_native_template_yaml_server as fixture


class B3OrdinaryRoute(fixture.NativeTemplateYAMLServerTests):
    async def test_b3_review_apply_fresh_inverse(self):
        from homeassistant.const import __version__
        self.assertEqual(__version__, "2026.12.0b3")
        runtime, mapping, uuids, original, factory, refresh, review = await self._prepared_review()
        operation, plan, original_json, composition = review
        hass = self.f.hass
        for value in (5, 7):
            await self.stimulus(value)

        async def caller():
            async with runtime.operation_lock:
                async def effect():
                    session = await factory.bind_prepared(hass, operation, plan,
                        guard=lambda: None, refresh=refresh)
                    try:
                        self.assertEqual(session.chain.baseline.receipt_json, original_json)
                        self.assertEqual(session.composition, composition)
                        return await session.apply()
                    finally:
                        session.close()
                return await self.module('recovery_controller')._drain_restore(effect())

        result = await hass.async_create_task(caller(), 'confirm actual YAML review', eager_start=False)
        self.assertEqual(result.status, 'applied')
        for old, new in mapping.items():
            self.assertEqual(self.f.entity.async_get(new).id, uuids[old])
        inspected = await runtime.recovery_inspect(hass, operation, plan.fingerprint,
            guard=lambda: None, refresh=refresh)
        self.assertTrue(inspected['eligible'])
        restored = await runtime.native_yaml_reverse(hass, operation, plan.fingerprint,
            guard=lambda: None, refresh=refresh)
        self.assertEqual(restored['state'], 'rolled_back')
        self.assertEqual((self.f.root / 'template.yaml').read_bytes(), original)
        baseline, reopened = runtime.preparations.resolve_composition(plan.native_inputs)
        self.assertEqual(baseline.receipt_json, original_json)
        self.assertEqual(reopened, composition)
        for old in mapping:
            self.assertEqual(self.f.entity.async_get(old).id, uuids[old])
        for value in (5, 7):
            await self.stimulus(value)
        history = self.module('history_guard').NativeHistoryGuard(
            self.module('recorder_guard').NativeRecorderGuard(hass))
        self.assertTrue(await history.verify(composition.source_history))
        self.assertTrue(await history.verify(composition.consumer_history))
        print('B3_ORDINARY_EVIDENCE inspect=eligible inverse=rolled_back source_history=verified consumer_history=verified', flush=True)
