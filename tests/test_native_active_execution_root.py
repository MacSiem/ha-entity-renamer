"""Running nested waits and accepted queues under the controlled reload contract.

Since 7b0b365 a plan that changes a Script/Automation uses
ControlledReloadComposition: after the explicit review warning the changed
Script/Automation is reloaded with allow_running, which stops its running and
queued executions (README "Decide before writing", CHANGELOG 5.0.0). The
retired selective active-execution transport, which carried running runs and
their trace history across the rename, is no longer reachable for new plans.
"""
import asyncio
import sys
import unittest

import test_native_template_mixed_yaml_server as mixed
import test_native_script_unrelated_wait as waits


def _frames(coro):
    """Observe coroutine chains only; do not alter scheduling or callbacks."""
    seen = set()
    while coro is not None and id(coro) not in seen:
        seen.add(id(coro))
        frame = getattr(coro, 'cr_frame', None) or getattr(coro, 'gi_frame', None)
        if frame is not None:
            yield frame
        coro = getattr(coro, 'cr_await', None) or getattr(coro, 'gi_yieldfrom', None)


def _wait_snapshot(run):
    from homeassistant.helpers.script import _ScriptRun
    code = _ScriptRun._async_wait_with_optional_timeout.__code__
    found = [(task, frame) for task in asyncio.all_tasks() for frame in _frames(task.get_coro())
             if frame.f_code is code and frame.f_locals.get('self') is run]
    if len(found) != 1:
        return None
    task, frame = found[0]
    handle = frame.f_locals['timeout_handle']
    future = frame.f_locals['timeout_future']
    if handle is None or future is None or handle.cancelled() or future.done():
        return None
    return (task, handle, handle.when(), future, frame.f_locals['unsub'], run._stop,
            run._context, run._variables, run._action, run._step)


async def _until(probe):
    async def poll():
        while not (result := probe()):
            await asyncio.sleep(0.01)
        return result
    return await asyncio.wait_for(poll(), 5)


@unittest.skipUnless(mixed.server.activation.fixture.fixtures.HAS_HA, 'actual pinned HA required')
class NativeActiveScriptRootTests(unittest.IsolatedAsyncioTestCase):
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

    def _permissions(self):
        """Read-only census of the reviewed reload permission (allow_running)."""
        hass = self.f.hass
        codes, observed = waits.reload_permission_codes(self.module), []
        tool = next(index for index in range(6) if sys.monitoring.get_tool(index) is None)
        sys.monitoring.use_tool_id(tool, 'active execution reviewed reload permission')
        sys.monitoring.register_callback(tool, sys.monitoring.events.PY_START,
            lambda code, offset: waits.observe_reload_permission(codes, hass, sys._getframe(1), observed))
        for code in codes:
            sys.monitoring.set_local_events(tool, code, sys.monitoring.events.PY_START)
        def close():
            for code in codes:
                sys.monitoring.set_local_events(tool, code, 0)
            sys.monitoring.register_callback(tool, sys.monitoring.events.PY_START, None)
            sys.monitoring.free_tool_id(tool)
        self.addCleanup(close)
        return observed

    async def _review_and_apply(self, runtime, mapping, refresh, unchanged):
        """Review admits the controlled reload without effect, then apply reloads."""
        review = await runtime.native_yaml_prepare(self.f.hass, mapping,
            actor_id='active-root-admin', guard=lambda: None, refresh=refresh)
        waits.assert_controlled_reload(self, runtime, runtime.reviews[review['operation_id']].plan)
        self.assertFalse(await runtime.journal.active())
        unchanged()
        permissions = self._permissions()
        result = await runtime.native_yaml_apply(self.f.hass, review['operation_id'], review['fingerprint'],
            actor_id='active-root-admin', guard=lambda: None, refresh=refresh)
        self.assertEqual(result['state'], 'applied')
        record = await runtime.journal.load(result['operation_id'])
        self.assertEqual(record.status, 'applied')
        waits.assert_controlled_reload(self, runtime, record.plan)
        self.assertTrue(permissions)
        self.assertTrue(all(allowed is True for _, allowed in permissions), permissions)
        _, composition = runtime.preparations.resolve_composition(record.plan.native_inputs)
        return result, composition

    async def test_active_nested_wait_and_queue_controlled_reload_forward_then_fresh_inverse(self):
        from homeassistant.core import Context
        from homeassistant.helpers.entity_component import DATA_INSTANCES
        runtime, mapping, uuids, _, original = await self.data(with_automation=False)
        hass, root = self.f.hass, self.f.root
        old, new = next(iter(mapping.items()))
        path = root / 'mixed_scripts.yaml'
        path.write_text('mixed_source:\n  mode: queued\n  max: 4\n  sequence:\n'
            '  - sequence:\n'
            '    - wait_for_trigger:\n      - trigger: event\n'
            '        event_type: active_transport_release\n'
            '      timeout: "00:05:00"\n      continue_on_timeout: false\n'
            '    - event: active_transport_result\n      event_data:\n'
            '        token: "{{ token }}"\n        value: "{{ states(' + repr(old) + ') }}"\n'
            'control_script:\n  sequence:\n  - event: active_transport_control\n')
        await hass.services.async_call('script', 'reload', {}, blocking=True, context=Context())
        await hass.async_block_till_done()
        original['mixed_scripts.yaml'] = path.read_bytes()
        await self.stimulus(17)
        await self._flush_documents()
        history = self.module('history_guard').NativeHistoryGuard(self.module('recorder_guard').NativeRecorderGuard(hass))
        before_history = await history.capture(mapping)
        def current():
            return next(e for e in hass.data[DATA_INSTANCES]['script'].entities if e.unique_id == 'mixed_source')
        entity = current()
        script = entity.script
        control = next(e for e in hass.data[DATA_INSTANCES]['script'].entities if e.unique_id == 'control_script')
        results, tasks, controls = [], [], []
        self.addCleanup(hass.bus.async_listen('active_transport_result', results.append))
        self.addCleanup(hass.bus.async_listen('active_transport_control', controls.append))
        await hass.services.async_call('script', 'control_script', {}, blocking=True, context=Context())
        await _until(lambda: len(controls) >= 1)
        self.assertEqual(len(controls), 1)

        async def pair(native, label):
            for number in (0, 1):
                tasks.append(hass.async_create_task(hass.services.async_call(
                    'script', 'mixed_source', {'token': f'{label}-{number}'},
                    blocking=True, context=Context()), f'active transport {label}-{number}'))
                await _until(lambda: len(native._runs) == number + 1)
            runs = tuple(native._runs)
            self.assertTrue(runs[0].lock_acquired)
            self.assertFalse(runs[1].lock_acquired)
            child = await _until(lambda: native._sequence_scripts.get(0))
            child_run = await _until(lambda: child._runs[0] if len(child._runs) == 1 else None)
            wait = await _until(lambda: _wait_snapshot(child_run))
            return runs, child, child_run, wait

        async def drain(native, expected):
            hass.bus.async_fire('active_transport_release')
            await _until(lambda: len(results) == expected + 1)
            hass.bus.async_fire('active_transport_release')
            await _until(lambda: len(results) == expected + 2 and not native._runs)

        async def refresh():
            self.assertTrue(runtime.operation_lock.locked())

        try:
            runs, child, child_run, wait = await pair(script, 'forward')
            def unchanged():
                self.assertIs(current(), entity)
                self.assertIs(entity.script, script)
                self.assertEqual(tuple(script._runs), runs)
                self.assertEqual(tuple(child._runs), (child_run,))
                self.assertEqual(_wait_snapshot(child_run), wait)
            result, composition = await self._review_and_apply(runtime, mapping, refresh, unchanged)
            # The reviewed reload replaced the changed Script and stopped both
            # accepted runs and the nested wait; none reached its event step.
            await asyncio.wait(tasks, timeout=5)
            self.assertTrue(all(task.done() for task in tasks))
            self.assertIsNot(current().script, script)
            self.assertFalse(script.is_running)
            self.assertIsNone(_wait_snapshot(child_run))
            hass.bus.async_fire('active_transport_release')
            await hass.async_block_till_done()
            self.assertEqual(results, [])
            # The unchanged independent Script keeps working.
            self.assertIs(next(e for e in hass.data[DATA_INSTANCES]['script'].entities
                               if e.unique_id == 'control_script'), control)
            await hass.services.async_call('script', 'control_script', {}, blocking=True, context=Context())
            await _until(lambda: len(controls) == 2)
            self.assertEqual(self.f.entity.async_get(new).id, uuids[old])
            self.assertIsNone(self.f.entity.async_get(old))
            self.assertNotEqual(path.read_bytes(), original['mixed_scripts.yaml'])
            inverse = await runtime.native_yaml_reverse(hass, result['operation_id'], result['fingerprint'],
                guard=lambda: None, refresh=refresh)
            self.assertEqual(inverse['state'], 'rolled_back')
            self.assertEqual(self.f.entity.async_get(old).id, uuids[old])
            self.assertIsNone(self.f.entity.async_get(new))
            for name, content in original.items():
                self.assertEqual((root / name).read_bytes(), content)
            restored_inspect = await runtime.recovery_inspect(hass, result['operation_id'], result['fingerprint'],
                guard=lambda: None, refresh=refresh)
            self.assertEqual(restored_inspect['state'], 'rolled_back')
            # A new accepted pair on the restored Script completes with the original ID.
            restored = current().script
            await pair(restored, 'history')
            await drain(restored, 0)
            self.assertEqual([(e.data['token'], str(e.data['value'])) for e in results],
                             [('history-0', '17'), ('history-1', '17')])
            self.assertTrue(await history.verify(before_history))
            self.assertTrue(await history.verify(composition.consumer_history))
        finally:
            # Normal HA stop service cleans up test runs if an assertion fails.
            await hass.services.async_call('script', 'turn_off', {'entity_id': current().entity_id}, blocking=True)
            await asyncio.gather(*tasks, return_exceptions=True)

    async def test_automation_nested_wait_and_queue_controlled_reload_forward_then_fresh_inverse(self):
        from homeassistant.core import Context
        from homeassistant.helpers.entity_component import DATA_INSTANCES
        runtime, mapping, uuids, _, original = await self.data()
        hass, root = self.f.hass, self.f.root
        old, new = next(iter(mapping.items()))
        control = type(self.producer)()
        control._attr_unique_id = 'active-transport-independent-control'
        control._attr_name = 'Active transport independent control'
        control._attr_native_value = 0
        await hass.data[DATA_INSTANCES]['sensor'].async_add_entities([control])
        await hass.async_block_till_done()
        script_path = root / 'mixed_scripts.yaml'
        script_path.write_text('mixed_source:\n  sequence:\n  - event: active_unused_script\n')
        path = root / 'mixed_automations.yaml'
        path.write_text('- id: mixed_source\n  alias: Active queued automation\n'
            '  initial_state: true\n  mode: queued\n  max: 4\n  triggers:\n'
            '  - trigger: state\n    entity_id: ' + control.entity_id + '\n'
            '  actions:\n  - sequence:\n    - wait_for_trigger:\n'
            '      - trigger: event\n        event_type: active_automation_release\n'
            '      timeout: "00:05:00"\n'
            '      continue_on_timeout: false\n    - event: active_automation_result\n'
            '      event_data:\n        token: "{{ trigger.to_state.state }}"\n'
            '        value: "{{ states(' + repr(old) + ') }}"\n')
        for domain in ('script', 'automation'):
            await hass.services.async_call(domain, 'reload', {}, blocking=True, context=Context())
        await hass.async_block_till_done()
        for file in (path, script_path):
            original[file.name] = file.read_bytes()
        await self.stimulus(17)
        await self._flush_documents()
        history = self.module('history_guard').NativeHistoryGuard(self.module('recorder_guard').NativeRecorderGuard(hass))
        before_history = await history.capture(mapping)
        def current():
            return next(e for e in hass.data[DATA_INSTANCES]['automation'].entities
                        if e.unique_id == 'mixed_source')
        entity = current()
        script = entity.action_script
        results = []
        self.addCleanup(hass.bus.async_listen('active_automation_result', results.append))

        async def pair(native, first):
            for number in (first, first + 1):
                control._attr_native_value = number
                control.async_write_ha_state()
                await _until(lambda: len(native._runs) == number - first + 1)
            runs = tuple(native._runs)
            self.assertTrue(runs[0].lock_acquired)
            self.assertFalse(runs[1].lock_acquired)
            child = await _until(lambda: native._sequence_scripts.get(0))
            run = await _until(lambda: child._runs[0] if child._runs else None)
            wait = await _until(lambda: _wait_snapshot(run))
            return runs, child, run, wait

        async def refresh():
            self.assertTrue(runtime.operation_lock.locked())

        try:
            runs, child, run, wait = await pair(script, 1)
            def unchanged():
                self.assertIs(current(), entity)
                self.assertIs(entity.action_script, script)
                self.assertEqual(tuple(script._runs), runs)
                self.assertEqual(tuple(child._runs), (run,))
                self.assertEqual(_wait_snapshot(run), wait)
            result, composition = await self._review_and_apply(runtime, mapping, refresh, unchanged)
            # The reviewed reload replaced the changed Automation and stopped
            # its accepted runs before their event step.
            await _until(lambda: not script._runs)
            self.assertIsNot(current().action_script, script)
            self.assertIsNone(_wait_snapshot(run))
            hass.bus.async_fire('active_automation_release')
            await hass.async_block_till_done()
            self.assertEqual(results, [])
            self.assertEqual(self.f.entity.async_get(new).id, uuids[old])
            self.assertIsNone(self.f.entity.async_get(old))
            inverse = await runtime.native_yaml_reverse(hass, result['operation_id'], result['fingerprint'],
                guard=lambda: None, refresh=refresh)
            self.assertEqual(inverse['state'], 'rolled_back')
            self.assertEqual(self.f.entity.async_get(old).id, uuids[old])
            self.assertIsNone(self.f.entity.async_get(new))
            for name, content in original.items():
                self.assertEqual((root / name).read_bytes(), content)
            # The restored Automation runs a new queued pair with the original ID.
            restored = current().action_script
            self.assertIsNot(restored, script)
            await pair(restored, 3)
            for count in (1, 2):
                hass.bus.async_fire('active_automation_release')
                await _until(lambda: len(results) == count)
            await _until(lambda: not restored._runs)
            self.assertEqual([(str(e.data['token']), str(e.data['value'])) for e in results],
                             [('3', '17'), ('4', '17')])
            self.assertTrue(await history.verify(before_history))
            self.assertTrue(await history.verify(composition.consumer_history))
        finally:
            await current().action_script.async_stop()
            await script.async_stop()

    async def test_read_only_pins_refuse_a_late_real_queue_entry(self):
        from homeassistant.core import Context
        from homeassistant.helpers.entity_component import DATA_INSTANCES
        _, mapping, _, _, _ = await self.data(with_automation=False)
        hass, root = self.f.hass, self.f.root
        old = next(iter(mapping))
        (root / 'mixed_scripts.yaml').write_text(
            'mixed_source:\n  mode: queued\n  max: 4\n  sequence:\n'
            '  - sequence:\n    - wait_for_trigger:\n      - trigger: event\n'
            '        event_type: active_transport_release\n      timeout: "00:05:00"\n'
            '    - event: active_transport_result\n      event_data:\n'
            '        value: "{{ states(' + repr(old) + ') }}"\n')
        await hass.services.async_call('script', 'reload', {}, blocking=True, context=Context())
        entity = next(e for e in hass.data[DATA_INSTANCES]['script'].entities if e.unique_id == 'mixed_source')
        script, tasks = entity.script, []
        try:
            for count in (1, 2):
                tasks.append(hass.async_create_task(hass.services.async_call(
                    'script', 'mixed_source', {}, blocking=True, context=Context()),
                    f'actual queue entry {count}'))
                await _until(lambda: len(script._runs) == count)
            child = await _until(lambda: script._sequence_scripts.get(0))
            run = await _until(lambda: child._runs[0] if child._runs else None)
            await _until(lambda: _wait_snapshot(run))
            pins = self.module('native_active_execution_pins').ActiveWaitPins.capture(script)
            pins.check()
            original_sequence = tuple(child.sequence)
            tasks.append(hass.async_create_task(hass.services.async_call(
                'script', 'mixed_source', {}, blocking=True, context=Context()), 'late queue entry'))
            await _until(lambda: len(script._runs) == 3)
            with self.assertRaises(self.module('transaction').Refused):
                pins.check()
            self.assertEqual(tuple(child.sequence), original_sequence)
            self.assertEqual(tuple(child._runs), (run,))
        finally:
            await hass.services.async_call('script', 'turn_off', {'entity_id': entity.entity_id}, blocking=True)
            await asyncio.gather(*tasks, return_exceptions=True)
