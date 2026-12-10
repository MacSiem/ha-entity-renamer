"""Interrupted ACK prefix of a controlled reload Script plan (no replay, no restore)."""
import unittest

import test_native_template_prefix_recovery as prefix


@unittest.skipUnless(prefix.server.activation.fixture.fixtures.HAS_HA, 'actual pinned HA required')
class NativeScriptPrefixRecoveryTests(unittest.IsolatedAsyncioTestCase):
    with_yaml = True
    asyncSetUp = prefix.NativeTemplatePrefixRecoveryTests.asyncSetUp
    _before_start = prefix.NativeTemplatePrefixRecoveryTests._before_start
    _flush_documents = prefix.NativeTemplatePrefixRecoveryTests._flush_documents
    prepare = prefix.NativeTemplatePrefixRecoveryTests.prepare
    emit = prefix.NativeTemplatePrefixRecoveryTests.emit
    _runtime = prefix.NativeTemplatePrefixRecoveryTests._runtime
    module = prefix.NativeTemplatePrefixRecoveryTests.module

    async def data(self, *, multiple):
        from homeassistant.config import async_hass_config_yaml
        from homeassistant.core import Context
        from homeassistant.setup import async_setup_component
        from homeassistant.helpers.entity_component import DATA_INSTANCES
        self.assertTrue(multiple)
        runtime, mapping, uuids, original = await prefix.server.NativeTemplateYAMLServerTests.data(
            self, multiple=True, variant='sensor')
        hass, root = self.f.hass, self.f.root
        first, second = sorted(mapping)
        path = root / 'prefix_scripts.yaml'
        path.write_text('prefix_read:\n  sequence:\n  - event: prefix_script_result\n' +
            '    event_data:\n      value: "{{ (states(' + repr(first) + ') | int(0)) + (states(' +
            repr(second) + ') | int(0)) }}"\n')
        configuration = root / 'configuration.yaml'
        configuration.write_text(configuration.read_text() + '\nscript: !include prefix_scripts.yaml\n')
        config = await async_hass_config_yaml(hass)
        self.assertTrue(await async_setup_component(hass, 'script', config))
        await hass.async_block_till_done()
        await self._flush_documents()
        self.script_bytes = path.read_bytes()
        self.script_entity = next(iter(hass.data[DATA_INSTANCES]['script'].entities))
        self.root_script = self.script_entity.script
        self.script_service = hass.services._services['script']['prefix_read']
        self.script_events = []
        self.addCleanup(hass.bus.async_listen('prefix_script_result',
            lambda event: self.script_events.append(str(event.data['value']))))
        self.prefix_runtime, self.prefix_ids = runtime, (first, second)
        return runtime, mapping, uuids, original

    async def stimulus(self, value):
        from homeassistant.core import Context
        await prefix.server.NativeTemplateYAMLServerTests.stimulus(self, value)
        hass = self.f.hass
        self.assertIs(self.script_entity.script, self.root_script)
        self.assertIs(hass.services._services['script']['prefix_read'], self.script_service)
        await hass.services.async_call('script', 'prefix_read', {}, blocking=True, context=Context())
        await hass.async_block_till_done()
        # Since 7b0b365 the plan is ControlledReloadComposition: dependents
        # switch only at its reviewed reload. Inside an interrupted registry
        # prefix the unchanged ORIGINAL Script still reads its original IDs,
        # so an already renamed source reads 0 (the retired selective Script
        # prefix route kept it bound to the renamed source).
        present = sum(hass.states.get(entity_id) is not None for entity_id in self.prefix_ids)
        self.assertEqual(self.script_events[-1], str(value * present))

    def _prefix_files(self):
        return {'prefix_scripts.yaml': self.script_bytes}

    async def _controlled_prefix_interruption(self, count, *, retained=False):
        """Interrupted ACK prefix of a ControlledReloadComposition plan.

        Since 7b0b365 every Automation/Script change takes the controlled
        reload route; the retired selective Script prefix route and its
        acknowledged-prefix fresh inverse are no longer reachable. An
        interrupted controlled plan is uncertain: its lifecycle evidence is
        never replayed (52d6d6a), so forward, fresh inverse and controller
        restore all refuse and leave the durable record, registry prefix and
        YAML exactly as they were (README: an uncertain state may require
        recovery from the full backup).
        """
        import asyncio
        from unittest.mock import patch
        runtime, mapping, uuids, original = await self.data(multiple=True)
        hass, root = self.f.hass, self.f.root
        Refused = self.module('transaction').Refused
        controlled = self.module('native_template_state_composition').ControlledReloadComposition
        journal_type = self.module('journal').DurableJournal
        actual_save = journal_type.save
        interrupted = []
        async def stop_after_ack(journal, record):
            await actual_save(journal, record)
            if (not interrupted and record.direction == 'forward'
                    and record.phases == ('verified',) * count + ('pending',) * (3 - count)):
                interrupted.append(record)
                raise asyncio.CancelledError('synthetic interruption after durable prefix ACK')
        async def refresh():
            self.assertTrue(runtime.operation_lock.locked())
        if retained:
            review = await runtime.native_yaml_prepare(hass, mapping, actor_id='synthetic-admin',
                guard=lambda: None, refresh=refresh)
            _, composition = runtime.preparations.resolve_composition(
                runtime.reviews[review['operation_id']].plan.native_inputs)
            self.assertIs(type(composition), controlled)
        with patch.object(journal_type, 'save', stop_after_ack):
            with self.assertRaises(asyncio.CancelledError):
                if retained:
                    await runtime.native_yaml_apply(hass, review['operation_id'], review['fingerprint'],
                        actor_id='synthetic-admin', guard=lambda: None, refresh=refresh)
                else:
                    await runtime.native_forward(hass, mapping, guard=lambda: None, refresh=refresh)
        self.assertEqual(len(interrupted), 1)
        record = interrupted[0]
        _, composition = runtime.preparations.resolve_composition(record.plan.native_inputs)
        self.assertIs(type(composition), controlled)
        if retained:
            keys = ('ha_entity_renamer.prepared', 'ha_entity_renamer.registry_receipts',
                    'ha_entity_renamer.migrations')
            snapshots = {key: (root / '.storage' / key).read_bytes() for key in keys}
            async with runtime.operation_lock:
                runtime.preparations, runtime.journal = await self.module('review_retention').async_reclaim_reviews(
                    hass, guard=lambda: None)
            self.assertEqual({key: (root / '.storage' / key).read_bytes() for key in keys}, snapshots,
                             'retention must preserve all uncertain-operation evidence exactly')
            self.assertFalse(runtime.reviews)
        first, second = sorted(mapping)
        def assert_unchanged():
            self.assertEqual((root / 'template.yaml').read_bytes(), original)
            for name, content in self._prefix_files().items():
                self.assertEqual((root / name).read_bytes(), content)
            self.assertIsNone(self.f.entity.async_get(first))
            self.assertEqual(self.f.entity.async_get(mapping[first]).id, uuids[first])
            self.assertEqual(self.f.entity.async_get(mapping[second] if count == 2 else second).id,
                             uuids[second])
            self.assertIsNone(self.f.entity.async_get(second if count == 2 else mapping[second]))
        async def assert_record():
            self.assertEqual(await runtime.journal.load(record.operation_id), record)
            self.assertEqual([row.operation_id for row in await runtime.journal.active()],
                             [record.operation_id])
        assert_unchanged()
        await assert_record()
        await self.stimulus(17)
        # No replay and no second operation while the uncertain record is active.
        with self.assertRaises((ValueError, Refused)):
            await runtime.native_forward(hass, mapping, guard=lambda: None, refresh=refresh)
        with self.assertRaisesRegex(Refused, '^automation_lifecycle_unconfirmed$'):
            await runtime.native_yaml_reverse(hass, record.operation_id, record.plan.fingerprint,
                guard=lambda: None, refresh=refresh)
        with self.assertRaises(Refused):
            await runtime.native_yaml_reverse(hass, record.operation_id, '0' * 64,
                guard=lambda: None, refresh=refresh)
        def revoked():
            raise PermissionError('synthetic administrator revoked')
        with self.assertRaises(PermissionError):
            await runtime.native_yaml_reverse(hass, record.operation_id, record.plan.fingerprint,
                guard=revoked, refresh=refresh)
        inspected = await runtime.recovery_inspect(hass, record.operation_id, record.plan.fingerprint,
            guard=lambda: None, refresh=refresh)
        self.assertEqual((inspected['state'], inspected['reason'], inspected['eligible']),
                         ('UNKNOWN', 'recovery_unproven', False))
        self.assertNotIn('change_summary', inspected)
        restored = await runtime.recovery_restore(hass, record.operation_id, record.plan.fingerprint,
            guard=lambda: None, refresh=refresh)
        self.assertEqual((restored['state'], restored['eligible']), ('UNKNOWN', False))
        assert_unchanged()
        await assert_record()
        await self.stimulus(23)
        assert_unchanged()
        # Dependents keep their original IDs until the reviewed reload (see stimulus).
        expected = '17' if count == 1 else '0'
        self.assertEqual(self.script_events, [expected, '23' if count == 1 else '0'])

    # The former ACK-prefix fresh-inverse cases (including controller inspection
    # and restore of an eligible prefix) proved the retired selective Script
    # prefix route; they are replaced by the controlled reload refusals.
    async def test_script_one_of_two_acknowledged_prefix_refuses_uncertain_recovery(self):
        await self._controlled_prefix_interruption(1)

    async def test_script_all_registry_acknowledged_before_yaml_refuses_uncertain_recovery(self):
        await self._controlled_prefix_interruption(2)

    async def test_script_leased_review_prefix_retention_preserves_uncertain_evidence(self):
        await self._controlled_prefix_interruption(1, retained=True)
