"""Interrupted ACK prefix of a controlled reload Automation+Script plan."""
import unittest

import test_native_script_prefix_recovery as script_prefix
import test_native_template_prefix_recovery as prefix


@unittest.skipUnless(prefix.server.activation.fixture.fixtures.HAS_HA, 'actual pinned HA required')
class NativeAutomationPrefixRecoveryTests(unittest.IsolatedAsyncioTestCase):
    with_yaml = True
    asyncSetUp = script_prefix.NativeScriptPrefixRecoveryTests.asyncSetUp
    _before_start = script_prefix.NativeScriptPrefixRecoveryTests._before_start
    _flush_documents = script_prefix.NativeScriptPrefixRecoveryTests._flush_documents
    prepare = script_prefix.NativeScriptPrefixRecoveryTests.prepare
    emit = script_prefix.NativeScriptPrefixRecoveryTests.emit
    _runtime = script_prefix.NativeScriptPrefixRecoveryTests._runtime
    module = script_prefix.NativeScriptPrefixRecoveryTests.module

    async def data(self, *, multiple):
        from homeassistant.config import async_hass_config_yaml
        from homeassistant.setup import async_setup_component
        from homeassistant.helpers.entity_component import DATA_INSTANCES
        result = await script_prefix.NativeScriptPrefixRecoveryTests.data(self, multiple=multiple)
        runtime, mapping, uuids, original = result
        hass, root = self.f.hass, self.f.root
        path = root / 'prefix_automations.yaml'
        path.write_text('- id: prefix_automation\n  alias: Synthetic prefix observer\n'
            '  initial_state: true\n  triggers:\n  - trigger: state\n'
            '    entity_id: [' + ', '.join(sorted(mapping)) + ']\n'
            '  actions:\n  - event: prefix_automation_result\n'
            '    event_data:\n      value: "{{ trigger.to_state.state }}"\n')
        config_path = root / 'configuration.yaml'
        config_path.write_text(config_path.read_text() + '\nautomation: !include prefix_automations.yaml\n')
        config = await async_hass_config_yaml(hass)
        self.assertTrue(await async_setup_component(hass, 'automation', config))
        await hass.async_block_till_done()
        await self._flush_documents()
        self.automation_bytes = path.read_bytes()
        self.automation_entity, = hass.data[DATA_INSTANCES]['automation'].entities
        self.automation_owners = (self.automation_entity.action_script, self.automation_entity.raw_config,
            self.automation_entity._trigger_config, self.automation_entity._async_detach_triggers)
        self.automation_events = []
        self.stimulus_counts = []
        self.addCleanup(hass.bus.async_listen('prefix_automation_result',
            lambda event: self.automation_events.append(str(event.data['value']))))
        return result

    _controlled_prefix_interruption = script_prefix.NativeScriptPrefixRecoveryTests._controlled_prefix_interruption

    async def stimulus(self, value):
        await script_prefix.NativeScriptPrefixRecoveryTests.stimulus(self, value)
        from homeassistant.helpers.entity_component import DATA_INSTANCES
        hass = self.f.hass
        current, = self.f.hass.data[DATA_INSTANCES]['automation'].entities
        self.assertIs(current, self.automation_entity)
        for actual, retained in zip((current.action_script, current.raw_config,
                current._trigger_config, current._async_detach_triggers), self.automation_owners, strict=True):
            self.assertIs(actual, retained)
        # ControlledReloadComposition (7b0b365): the ORIGINAL Automation keeps
        # its original trigger IDs until the reviewed reload, so inside an
        # interrupted prefix only sources still at their original ID trigger.
        present = sum(hass.states.get(entity_id) is not None for entity_id in self.prefix_ids)
        self.stimulus_counts.append(present)
        if present:
            self.assertEqual(self.automation_events[-present:], [str(value)] * present)

    def _prefix_files(self):
        return {'prefix_scripts.yaml': self.script_bytes, 'prefix_automations.yaml': self.automation_bytes}

    async def _interrupted(self, count, **kwargs):
        await self._controlled_prefix_interruption(count, **kwargs)
        # The ORIGINAL Automation object stays installed; only sources still at
        # their original ID trigger it while the plan is uncertain.
        self.assertEqual(self.stimulus_counts, [2 - count] * 2)
        # Each ACK'd registry rename removes the old state (to_state None ->
        # ''), observed once natively by the original Automation; nothing more.
        self.assertEqual(self.automation_events,
                         [''] * count + ['17'] * (2 - count) + ['23'] * (2 - count))

    # The former ACK-prefix fresh-inverse cases proved the retired selective
    # Automation+Script prefix route (7b0b365); see _controlled_prefix_interruption.
    async def test_automation_one_of_two_acknowledged_prefix_refuses_uncertain_recovery(self):
        await self._interrupted(1)

    async def test_automation_all_registry_acknowledged_before_yaml_refuses_uncertain_recovery(self):
        await self._interrupted(2)

    async def test_automation_retained_prefix_review_retention_preserves_uncertain_evidence(self):
        await self._interrupted(1, retained=True)
