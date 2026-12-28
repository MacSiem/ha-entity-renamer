"""Exercise the normal prepared Review and fresh inverse on pinned b3."""
import unittest
import test_native_template_yaml_server as fixture

# 2026.12.0 uses the 2026.12.0b3 profile (core_profile.ALIASES).
B3_PROFILE = ('2026.12.0b3', '2026.12.0', '2026.12.1', '2026.12.2', '2026.12.3')


class B3OrdinaryRoute(fixture.NativeTemplateYAMLServerTests):
    async def _before_start(self, hass, root):
        # Qualify this isolated recorder/HTTP fixture for exactly b3 without
        # extending the callback qualification of other native test classes.
        import socket
        from homeassistant import auth
        from homeassistant.const import __version__
        from homeassistant.helpers.recorder import async_initialize_recorder
        from homeassistant.setup import async_setup_component
        self.assertIn(__version__, B3_PROFILE)
        async_initialize_recorder(hass)
        self.assertTrue(await async_setup_component(hass, 'recorder', {'recorder': {
            'db_url': 'sqlite:///' + str(root / 'fixture.db'), 'commit_interval': 0,
            'auto_purge': False, 'auto_repack': False}}))
        hass.auth = await auth.auth_manager_from_config(hass, [], [])
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]
        self.assertTrue(await async_setup_component(hass, 'http', {'http': {
            'server_host': '127.0.0.1', 'server_port': port}}))
        from homeassistant.components.config import automation, script, scene
        for editor in (automation, script, scene):
            self.assertTrue(editor.async_setup(hass))

    async def test_b3_review_apply_fresh_inverse(self):
        from homeassistant.const import __version__
        self.assertIn(__version__, B3_PROFILE)
        runtime, mapping, uuids, original = await self.data(variant='sensor')
        hass = self.f.hass
        self.assertNotIn('powercalc', hass.config.components)
        old, new = next(iter(mapping.items()))

        async def refresh():
            self.assertTrue(runtime.operation_lock.locked())

        review = await runtime.native_yaml_prepare(hass, mapping, actor_id='b3-ordinary',
            guard=lambda: None, refresh=refresh)
        operation, fingerprint = review['operation_id'], review['fingerprint']
        plan = runtime.reviews[operation].plan
        baseline, composition = runtime.preparations.resolve_composition(plan.native_inputs)
        self.assertIs(type(composition), self.module('native_template_state_composition').TemplateStateComposition)
        encoded = self.module('native_template_composition').encode_composition(composition, baseline)
        self.assertEqual(encoded['profile'], 'template_state_binding_v3')
        self.assertEqual(composition.state_config_program.sha256, composition.coverage_sha256)
        self.assertEqual(baseline.receipt.changed_domains, ('template',))
        self.assertEqual(review['entity_count'], 1)
        original_json = baseline.receipt_json
        await self.stimulus(5)
        result = await runtime.native_yaml_apply(hass, operation, fingerprint, actor_id='b3-ordinary',
            guard=lambda: None, refresh=refresh)
        self.assertEqual(result['state'], 'applied', result)
        self.assertIsNone(self.f.entity.async_get(old))
        self.assertEqual(self.f.entity.async_get(new).id, uuids[old])
        await self.stimulus(7)
        inspected = await runtime.recovery_inspect(hass, operation, fingerprint,
            guard=lambda: None, refresh=refresh)
        self.assertTrue(inspected['eligible'], inspected)
        restored = await runtime.recovery_restore(hass, operation, fingerprint,
            guard=lambda: None, refresh=refresh)
        self.assertEqual(restored['state'], 'rolled_back', restored)
        self.assertEqual((self.f.root / 'template.yaml').read_bytes(), original)
        baseline, reopened = runtime.preparations.resolve_composition(plan.native_inputs)
        self.assertEqual(baseline.receipt_json, original_json)
        self.assertEqual(reopened, composition)
        self.assertEqual(self.f.entity.async_get(old).id, uuids[old])
        self.assertIsNone(self.f.entity.async_get(new))
        await self.stimulus(11)
        history = self.module('history_guard').NativeHistoryGuard(
            self.module('recorder_guard').NativeRecorderGuard(hass))
        self.assertTrue(await history.verify(composition.source_history))
        self.assertTrue(await history.verify(composition.consumer_history))
        print('B3_ORDINARY_EVIDENCE profile=template_state_binding_v3 inspect=eligible inverse=rolled_back source_history=verified consumer_history=verified', flush=True)
