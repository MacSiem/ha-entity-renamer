"""Controlled reload keeps unrelated real Script executions; busy targets are reloaded.

Since 7b0b365 every plan that changes an Automation/Script uses
ControlledReloadComposition: the reviewed reload may interrupt running
executions after the explicit warning (README "Decide before writing",
CHANGELOG 5.0.0). The retired selective ScriptTemplateState route, which
refused busy targets, is no longer reachable for new plans.
"""
import asyncio
import sys
import unittest

import test_native_template_mixed_yaml_server as mixed
from native_script_wait_witness import NativeScriptWaitWitness


def reload_permission_codes(module):
    """Native writers that receive the reviewed reload permission."""
    return (module('dependent_yaml_runtime').DependentYAMLRuntime.__init__.__code__,
            module('native_automation_transition').NativeAutomationTransition.__init__.__code__)


def observe_reload_permission(codes, hass, frame, observed):
    """Read-only: record allow_running of a native writer built for this hass."""
    local = frame.f_locals
    if any(frame.f_code is code for code in codes) and local.get('hass') is hass:
        observed.append((frame.f_code.co_qualname, local['allow_running']))
        return True
    return False


def assert_controlled_reload(case, runtime, plan):
    _, composition = runtime.preparations.resolve_composition(plan.native_inputs)
    case.assertIs(type(composition),
                  case.module('native_template_state_composition').ControlledReloadComposition)


async def settle_task(task):
    """Wait for a native service task without re-raising its own outcome."""
    await asyncio.wait({task}, timeout=5)
    if task.done() and not task.cancelled():
        task.exception()
    return task.done()


@unittest.skipUnless(mixed.server.activation.fixture.fixtures.HAS_HA, 'actual pinned HA required')
class NativeScriptUnrelatedWaitTests(unittest.IsolatedAsyncioTestCase):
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

    async def test_unrelated_script_actual_wait_survives_full_forward_and_fresh_inverse(self):
        await self._wait_case(affected=False)

    async def test_affected_script_actual_wait_is_interrupted_by_reviewed_controlled_reload(self):
        await self._wait_case(affected=True)

    async def test_legacy_reload_profile_busy_unrelated_script_reviews_and_survives_controlled_reload(self):
        await self._wait_case(affected=False, legacy=True)

    async def test_legacy_reload_profile_observing_trigger_refuses_review(self):
        if not mixed.observing_trigger_refused_on_this_core():
            self.skipTest('11.1 quiesces the trigger; 12.0b3 refuses the automation scope earlier')
        runtime, mapping, _, _, original = await self.data(with_automation=True, trigger_to=None)
        root = self.f.root
        await mixed.assert_observing_trigger_refused(self, runtime, mapping,
            protected={root / name: raw for name, raw in original.items()})

    async def _wait_case(self, *, affected, legacy=False):
        from homeassistant.core import Context
        from homeassistant.helpers.entity_component import DATA_INSTANCES
        # The legacy automation trigger has a `to:` so it never observes the
        # rename; the observing form is refused in Review (separate test).
        runtime, mapping, uuids, _, _ = await self.data(with_automation=legacy)
        hass, root = self.f.hass, self.f.root
        old = next(iter(mapping))
        path = root / 'mixed_scripts.yaml'
        key = 'mixed_source' if affected else 'foreign_wait'
        body = key + ':\n  sequence:\n  - event: script_wait_started\n'
        if affected:
            body += '    event_data:\n      value: "{{ states(' + repr(old) + ') }}"\n'
        body += ('  - wait_for_trigger:\n    - trigger: event\n' +
            '      event_type: script_wait_release\n    timeout: "00:05:00"\n' +
            '    continue_on_timeout: false\n  - event: script_wait_finished\n')
        path.write_text(body if affected else path.read_text() + body)
        await hass.services.async_call('script', 'reload', {}, blocking=True, context=Context())
        await hass.async_block_till_done()
        await self.stimulus(17)
        await self._flush_documents()
        original = {name: (root / name).read_bytes()
                    for name in ('configuration.yaml', 'template.yaml', 'mixed_scripts.yaml')}
        entity = next(entity for entity in hass.data[DATA_INSTANCES]['script'].entities if entity.unique_id == key)
        script = entity.script
        service = hass.services._services['script'][key]
        events = []
        for kind in ('script_wait_started', 'script_wait_finished'):
            self.addCleanup(hass.bus.async_listen(kind, lambda event: events.append(event.event_type)))
        witness = NativeScriptWaitWitness(hass, script)
        io = self.module('native_registry').NativeRegistryIO
        code, calls, permissions = io.mutate.__code__, [], []
        permission_codes = reload_permission_codes(self.module)
        tool = next(index for index in range(6) if sys.monitoring.get_tool(index) is None)
        sys.monitoring.use_tool_id(tool, 'actual Script root native API count')
        def started(code_arg, offset):
            frame = sys._getframe(1)
            if observe_reload_permission(permission_codes, hass, frame, permissions):
                return
            actor = frame.f_locals.get('self')
            if actor.hass is hass:
                calls.append(actor)
        sys.monitoring.register_callback(tool, sys.monitoring.events.PY_START, started)
        for observed in (code, *permission_codes):
            sys.monitoring.set_local_events(tool, observed, sys.monitoring.events.PY_START)
        task = hass.async_create_task(hass.services.async_call('script', key, {}, blocking=True,
            context=Context()), 'actual native Script wait service', eager_start=False)
        def same_wait():
            self.assertIs(entity.script, script)
            self.assertIs(hass.services._services['script'][key], service)
            witness.assert_live(self)
        async def refresh():
            self.assertTrue(runtime.operation_lock.locked())
        try:
            await asyncio.wait_for(witness.ready, 5)
            same_wait()
            if legacy:
                # Review only: the controlled reload contract is admitted with
                # no operation record and no native API; the run stays live.
                review = await runtime.native_yaml_prepare(hass, mapping, actor_id='synthetic-admin',
                    guard=lambda: None, refresh=refresh)
                assert_controlled_reload(self, runtime, runtime.reviews[review['operation_id']].plan)
                self.assertEqual(calls, [])
                self.assertFalse(await runtime.journal.active())
                same_wait()
                result = await runtime.native_yaml_apply(hass, review['operation_id'], review['fingerprint'],
                    actor_id='synthetic-admin', guard=lambda: None, refresh=refresh)
            else:
                result = await runtime.native_forward(hass, mapping, guard=lambda: None, refresh=refresh)
            self.assertEqual(result['state'], 'applied')
            self.assertTrue(permissions)
            self.assertTrue(all(allowed is True for _, allowed in permissions), permissions)
            if affected:
                # The reviewed reload replaced the affected Script: its running
                # execution was stopped and never reached its final step.
                self.assertTrue(await settle_task(task))
                self.assertTrue(witness.held['task'].done())
                self.assertTrue(witness.held['handle'].cancelled())
                self.assertIsNot(next(entity for entity in hass.data[DATA_INSTANCES]['script'].entities
                                      if entity.unique_id == key).script, script)
            else:
                same_wait()
            record = await runtime.journal.load(result['operation_id'])
            self.assertEqual(record.status, 'applied')
            assert_controlled_reload(self, runtime, record.plan)
            for previous, proposed in mapping.items():
                self.assertEqual(self.f.entity.async_get(proposed).id, uuids[previous])
                self.assertIsNone(self.f.entity.async_get(previous))
            step = record.plan.steps[-1]
            change = self.module('prepared').decode_change(runtime.preparations.resolve(
                step.prepared_ref, runtime.preparations.plans[step.prepared_ref]['digest']))
            native = self.module('yaml_runtime_observer')
            observer = native.NativeYAMLRuntimeReadback(hass)
            rows, _ = observer._projection('script')
            self.assertIn(key, [row[0] for row in rows])
            self.assertFalse(native._pending_native_work(hass, change.receipt.changed_domains))
            if not affected:
                # A running Script keeps the runtime position unresolved.
                self.assertEqual(observer._sample(change), (self.module('transaction').Position.UNKNOWN, ()))
            inverse = await runtime.native_yaml_reverse(hass, result['operation_id'], result['fingerprint'],
                guard=lambda: None, refresh=refresh)
            self.assertEqual(inverse['state'], 'rolled_back')
            self.assertEqual(len(calls), 2)
            if not affected:
                same_wait()
            for previous, proposed in mapping.items():
                self.assertEqual(self.f.entity.async_get(previous).id, uuids[previous])
                self.assertIsNone(self.f.entity.async_get(proposed))
            for name, contents in original.items():
                self.assertEqual((root / name).read_bytes(), contents)
            self.assertEqual(events, ['script_wait_started'])
            self.assertFalse(runtime.operation_lock.locked())
        finally:
            for observed in (code, *permission_codes):
                sys.monitoring.set_local_events(tool, observed, 0)
            sys.monitoring.register_callback(tool, sys.monitoring.events.PY_START, None)
            sys.monitoring.free_tool_id(tool)
            witness.close()
            hass.bus.async_fire('script_wait_release')
            self.assertTrue(await settle_task(task))
            await hass.async_block_till_done()
        self.assertEqual(events, ['script_wait_started'] if affected
                         else ['script_wait_started', 'script_wait_finished'])
