"""Actual whole Root Script config/actions/fresh inverse qualification.

Since 7b0b365 a plan that changes a Script uses ControlledReloadComposition:
the changed Script is reloaded after the explicit review warning instead of
the retired selective ScriptTemplateState prefix route, which kept the same
native Script objects. These cases assert the controlled reload contract.
"""
import sys
import unittest

import test_native_template_mixed_yaml_server as mixed
import test_native_script_unrelated_wait as waits


@unittest.skipUnless(mixed.server.activation.fixture.fixtures.HAS_HA, 'actual pinned HA required')
class NativeScriptPrefixRootTests(unittest.IsolatedAsyncioTestCase):
    with_yaml = True
    asyncSetUp = mixed.NativeTemplateMixedYAMLServerTests.asyncSetUp
    _before_start = mixed.NativeTemplateMixedYAMLServerTests._before_start
    _flush_documents = mixed.NativeTemplateMixedYAMLServerTests._flush_documents
    prepare = mixed.NativeTemplateMixedYAMLServerTests.prepare
    emit = mixed.NativeTemplateMixedYAMLServerTests.emit
    _runtime = mixed.NativeTemplateMixedYAMLServerTests._runtime
    module = mixed.NativeTemplateMixedYAMLServerTests.module
    stimulus = mixed.NativeTemplateMixedYAMLServerTests.stimulus
    data = mixed.NativeTemplateMixedYAMLServerTests.data

    async def test_script_nested_actions_controlled_reload_forward_and_fresh_inverse(self):
        from homeassistant.core import Context
        from homeassistant.helpers.entity_component import DATA_INSTANCES
        runtime, mapping, uuids, _, original = await self.data(with_automation=False)
        hass, root = self.f.hass, self.f.root
        old = next(iter(mapping))
        script_path = root / 'mixed_scripts.yaml'
        script_path.write_text('mixed_source:\n  variables:\n    source: ' + old +
            '\n    alias: "{{ source }}"\n  sequence:\n' +
            '    - if: "{{ states(' + repr(old) + ') | int(0) > 0 }}"\n' +
            '      then:\n        - event: mixed_yaml_script_result\n' +
            '          event_data:\n            value: "{{ states(alias) }}"\n' +
            '      else:\n        - event: mixed_yaml_script_result\n' +
            '          event_data: {value: empty}\n')
        await hass.services.async_call('script', 'reload', {}, blocking=True, context=Context())
        await hass.async_block_till_done()
        original['mixed_scripts.yaml'] = script_path.read_bytes()
        await self.stimulus(17)
        events = []
        self.addCleanup(hass.bus.async_listen('mixed_yaml_script_result',
            lambda event: events.append(str(event.data['value']))))
        await hass.services.async_call('script', 'mixed_source', {}, blocking=True, context=Context())
        await hass.async_block_till_done()
        self.assertEqual(events, ['17'])
        entity = next(iter(hass.data[DATA_INSTANCES]['script'].entities))
        script, raw, variables = entity.script, entity.raw_config, entity.script.variables
        service = hass.services._services['script']['mixed_source']
        source = self.producer
        self.assertTrue(script._if_data)
        await self._flush_documents()
        history = self.module('history_guard').NativeHistoryGuard(self.module('recorder_guard').NativeRecorderGuard(hass))
        before_history = await history.capture(mapping)
        def reloaded():
            # The reviewed reload replaces the changed Script's native objects;
            # the logical Script, its service and the producer remain.
            current, = hass.data[DATA_INSTANCES]['script'].entities
            self.assertEqual(current.unique_id, 'mixed_source')
            self.assertIsNot(current.script, script)
            self.assertIsNot(hass.services._services['script']['mixed_source'], service)
            self.assertIs(self.producer, source)
        async def refresh():
            self.assertTrue(runtime.operation_lock.locked())
        with mixed.native_diagnostics(self.module):
            result = await runtime.native_forward(hass, mapping, guard=lambda: None, refresh=refresh)
            self.assertEqual(result['state'], 'applied')
            reloaded()
            record = await runtime.journal.load(result['operation_id'])
            self.assertEqual(record.status, 'applied')
            baseline, composition = runtime.preparations.resolve_composition(record.plan.native_inputs)
            self.assertIs(type(composition), self.module('native_template_state_composition').ControlledReloadComposition)
            original_ref, receipt_bytes = record.plan.native_inputs, baseline.receipt_json
            self.assertIs(composition.migration_ready, False)
            for previous, proposed in mapping.items():
                self.assertIsNone(self.f.entity.async_get(previous))
                self.assertEqual(self.f.entity.async_get(proposed).id, uuids[previous])
                self.assertEqual(source.entity_id, proposed)
            self.assertEqual(events, ['17'], 'rename must not execute any Script action')
            await self.stimulus(13)
            await hass.services.async_call('script', 'mixed_source', {}, blocking=True, context=Context())
            await hass.async_block_till_done()
            self.assertEqual(events, ['17', '13'])
            reverse = await runtime.native_yaml_reverse(hass, result['operation_id'], result['fingerprint'],
                guard=lambda: None, refresh=refresh)
            self.assertEqual(reverse['state'], 'rolled_back')
            reloaded()
            reopened, restored = runtime.preparations.resolve_composition(record.plan.native_inputs)
            self.assertEqual((record.plan.native_inputs, reopened.receipt_json, restored),
                             (original_ref, receipt_bytes, composition))
            for path, contents in original.items():
                self.assertEqual((root / path).read_bytes(), contents)
            self.assertEqual(events, ['17', '13'])
            await self.stimulus(23)
            await hass.services.async_call('script', 'mixed_source', {}, blocking=True, context=Context())
            await hass.async_block_till_done()
            self.assertEqual(events, ['17', '13', '23'])
            reloaded()
            self.assertEqual(self.f.entity.async_get(old).id, uuids[old])
            self.assertEqual(source.entity_id, old)
            self.assertTrue(await history.verify(before_history))
            self.assertTrue(await history.verify(composition.consumer_history))
            self.assertFalse(runtime.operation_lock.locked())

    async def test_script_authorization_loss_after_intent_refuses_before_effect(self):
        from homeassistant.core import Context
        from homeassistant.helpers.entity_component import DATA_INSTANCES
        from homeassistant.helpers.entity_platform import async_get_platforms
        runtime, mapping, uuids, _, original = await self.data(with_automation=False)
        hass, root = self.f.hass, self.f.root
        await self.stimulus(17)
        events = []
        self.addCleanup(hass.bus.async_listen('mixed_yaml_script_result',
            lambda event: events.append(str(event.data['value']))))
        await hass.services.async_call('script', 'mixed_source', {}, blocking=True, context=Context())
        await hass.async_block_till_done()
        self.assertEqual(events, ['17'])
        entity = next(iter(hass.data[DATA_INSTANCES]['script'].entities))
        script, service = entity.script, hass.services._services['script']['mixed_source']
        graph = self.module('native_script_config_transport')._graph
        before_graph = graph(entity.raw_config), graph(script.sequence), graph(script.variables)
        templates = tuple(entity for platform in async_get_platforms(hass, 'template')
                          for entity in platform.entities.values())
        trackers = tuple(entity._template_result_info for entity in templates)
        await self._flush_documents()
        # The controlled reload route has no selective source handoff; revoke
        # authorization at the first durable intent, before any native effect.
        coordinator = self.module('transaction').Coordinator
        io_type = self.module('native_registry').NativeRegistryIO
        codes = coordinator._phase.__code__, io_type.mutate.__code__
        sources, attempts, revoked = [], [], False
        def guard():
            if revoked:
                raise PermissionError('actual Script root final authorization revoked after intent')
        async def refresh():
            guard()
        tool = next(index for index in range(6) if sys.monitoring.get_tool(index) is None)
        sys.monitoring.use_tool_id(tool, 'Script root pre-API authorization refusal')
        def started(code, offset):
            nonlocal revoked
            local = sys._getframe(1).f_locals
            if code is codes[0]:
                if local.get('phase') == 'intent' and not revoked:
                    sources.append(local['record'])
                    revoked = True
                return
            if local.get('self').hass is hass:
                attempts.append(local['self'])
        try:
            sys.monitoring.register_callback(tool, sys.monitoring.events.PY_START, started)
            for code in codes:
                sys.monitoring.set_local_events(tool, code, sys.monitoring.events.PY_START)
            tools_before = tuple(sys.monitoring.get_tool(index) for index in range(6))
            with self.assertRaises((PermissionError, self.module('transaction').Refused)):
                await runtime.native_forward(hass, mapping, guard=guard, refresh=refresh)
            self.assertEqual(len(sources), 1)
            _, composition = runtime.preparations.resolve_composition(sources[0].plan.native_inputs)
            self.assertIs(type(composition), self.module('native_template_state_composition').ControlledReloadComposition)
            self.assertEqual(attempts, [])
            self.assertEqual(events, ['17'])
            self.assertEqual((graph(entity.raw_config), graph(script.sequence), graph(script.variables)), before_graph)
            self.assertIs(entity.script, script)
            self.assertIs(hass.services._services['script']['mixed_source'], service)
            self.assertTrue(all(entity._template_result_info is tracker
                                for entity, tracker in zip(templates, trackers, strict=True)))
            self.assertEqual(tuple(sys.monitoring.get_tool(index) for index in range(6)), tools_before)
            for old, new in mapping.items():
                self.assertEqual(self.f.entity.async_get(old).id, uuids[old])
                self.assertIsNone(self.f.entity.async_get(new))
            for path, contents in original.items():
                self.assertEqual((root / path).read_bytes(), contents)
            self.assertFalse(runtime.operation_lock.locked())
            records = await runtime.journal.active()
            self.assertEqual(len(records), 1)
            self.assertNotEqual(records[0].status, 'applied')
            await self.stimulus(23)
            await hass.services.async_call('script', 'mixed_source', {}, blocking=True, context=Context())
            await hass.async_block_till_done()
            self.assertEqual(events, ['17', '23'])
        finally:
            for code in codes:
                sys.monitoring.set_local_events(tool, code, 0)
            sys.monitoring.register_callback(tool, sys.monitoring.events.PY_START, None)
            sys.monitoring.free_tool_id(tool)

    async def test_script_two_sources_controlled_reload_forward_and_fresh_inverse(self):
        from homeassistant.core import Context
        from homeassistant.helpers.entity_component import DATA_INSTANCES
        from homeassistant.helpers.entity_platform import async_get_platforms
        runtime, mapping, uuids, _, original = await self.data(with_automation=False)
        hass, root = self.f.hass, self.f.root
        first = next(iter(mapping))
        other = type(self.producer)()
        other._attr_unique_id = 'script-prefix-second-native-producer'
        other._attr_name = 'Script prefix other source'
        other._attr_native_value = 7
        await hass.data[DATA_INSTANCES]['sensor'].async_add_entities([other])
        second = other.entity_id
        mapping[second] = 'sensor.script_prefix_other_next'
        uuids[second] = self.f.entity.async_get(second).id
        template_path = root / 'template.yaml'
        template_path.write_text(template_path.read_text() +
            '- unique_id: script_prefix_other\n  sensor:\n  - unique_id: value\n' +
            '    name: Script prefix other consumer\n' +
            '    state: "{{ states(' + repr(second) + ') | int(0) * 3 }}"\n')
        script_path = root / 'mixed_scripts.yaml'
        script_path.write_text('mixed_source:\n  sequence:\n' +
            '  - event: mixed_yaml_script_result\n    event_data:\n' +
            '      value: "{{ (states(' + repr(first) + ') | int(0)) + (states(' +
            repr(second) + ') | int(0)) }}"\n')
        for domain in ('template', 'script'):
            await hass.services.async_call(domain, 'reload', {}, blocking=True, context=Context())
        await hass.async_block_till_done()
        for name in ('template.yaml', 'mixed_scripts.yaml'):
            original[name] = (root / name).read_bytes()
        self.identities = {(platform.domain, entity.unique_id):
            (entity.entity_id, None if (row := self.f.entity.async_get(entity.entity_id)) is None else row.id)
            for platform in async_get_platforms(hass, 'template') for entity in platform.entities.values()}
        await self.stimulus(17)
        await self._flush_documents()
        events = []
        self.addCleanup(hass.bus.async_listen('mixed_yaml_script_result',
            lambda event: events.append(str(event.data['value']))))
        await hass.services.async_call('script', 'mixed_source', {}, blocking=True, context=Context())
        await hass.async_block_till_done()
        self.assertEqual(events, ['24'])
        entity = next(iter(hass.data[DATA_INSTANCES]['script'].entities))
        script, service = entity.script, hass.services._services['script']['mixed_source']
        history = self.module('history_guard').NativeHistoryGuard(self.module('recorder_guard').NativeRecorderGuard(hass))
        before_history = await history.capture(mapping)
        codes, permissions = waits.reload_permission_codes(self.module), []
        tool = next(index for index in range(6) if sys.monitoring.get_tool(index) is None)
        sys.monitoring.use_tool_id(tool, 'actual reviewed Script reload permission')
        def started(code_arg, offset):
            waits.observe_reload_permission(codes, hass, sys._getframe(1), permissions)
        async def refresh():
            self.assertTrue(runtime.operation_lock.locked())
        try:
            sys.monitoring.register_callback(tool, sys.monitoring.events.PY_START, started)
            for code in codes:
                sys.monitoring.set_local_events(tool, code, sys.monitoring.events.PY_START)
            result = await runtime.native_forward(hass, mapping, guard=lambda: None, refresh=refresh)
            self.assertEqual(result['state'], 'applied')
            self.assertEqual(events, ['24'])
            record = await runtime.journal.load(result['operation_id'])
            self.assertEqual(record.status, 'applied')
            baseline, composition = runtime.preparations.resolve_composition(record.plan.native_inputs)
            self.assertIs(type(composition), self.module('native_template_state_composition').ControlledReloadComposition)
            self.assertTrue(permissions)
            self.assertTrue(all(allowed is True for _, allowed in permissions), permissions)
            for old, new in mapping.items():
                self.assertIsNone(self.f.entity.async_get(old))
                self.assertEqual(self.f.entity.async_get(new).id, uuids[old])
            # Both sources were moved in one reviewed reload of the Script.
            self.assertIsNot(next(iter(hass.data[DATA_INSTANCES]['script'].entities)).script, script)
            other._attr_native_value = 19
            other.async_write_ha_state()
            await self.stimulus(13)
            self.assertEqual(hass.states.get(other.entity_id).state, '19')
            await hass.services.async_call('script', 'mixed_source', {}, blocking=True, context=Context())
            await hass.async_block_till_done()
            self.assertEqual(events, ['24', '32'])
            reverse = await runtime.native_yaml_reverse(hass, result['operation_id'], result['fingerprint'],
                guard=lambda: None, refresh=refresh)
            self.assertEqual(reverse['state'], 'rolled_back')
            self.assertEqual(events, ['24', '32'])
            for old, new in mapping.items():
                self.assertEqual(self.f.entity.async_get(old).id, uuids[old])
                self.assertIsNone(self.f.entity.async_get(new))
            for path, contents in original.items():
                self.assertEqual((root / path).read_bytes(), contents)
            other._attr_native_value = 29
            other.async_write_ha_state()
            await self.stimulus(23)
            await hass.services.async_call('script', 'mixed_source', {}, blocking=True, context=Context())
            await hass.async_block_till_done()
            self.assertEqual(events, ['24', '32', '52'])
            self.assertTrue(await history.verify(before_history))
            self.assertTrue(await history.verify(composition.consumer_history))
            self.assertFalse(runtime.operation_lock.locked())
        finally:
            for code in codes:
                sys.monitoring.set_local_events(tool, code, 0)
            sys.monitoring.register_callback(tool, sys.monitoring.events.PY_START, None)
            sys.monitoring.free_tool_id(tool)
