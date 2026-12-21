"""Replacement native tests for the 5.0.0 controlled reload contract.

REDUCTION-AUDIT (06.12) kept five gaps open after the retired selective
duration and active-execution tests were rewritten:

* gap 1: a native wait released while apply is inside its registry/source
  effects (former ``test_automation_native_wait_releases_during_actual_source_drain``);
* gap 2: a native ``for:`` timer that becomes ready and fires while Review is
  being prepared (former ``test_actual_root_preinstall_ready_refuses_without_effect_then_same_native_f``);
* gap 3: an unrelated Automation with a pending ``for:`` timer around a
  controlled apply and inverse (former ``duration_control``);
* shape 12: two duration-bearing Automations sharing one native callback list;
* shape 13: a ``for:`` template that depends on a second renamed entity.

Only fixture configuration, producer states and read-only sys.monitoring are
used. Deadlines and contexts are observed, never changed; timers expire in
real time.
"""
from core_versions import CORE_12
import asyncio
import json
import sys
import time
import unittest

import test_native_template_mixed_yaml_server as mixed
import test_native_automation_duration_prefix_root as duration
import test_native_active_execution_root as active
import test_native_script_unrelated_wait as waits

REFUSED = 'template_forward_automation_runtime_unqualified'


def _monitor(case, codes, callback, label):
    """PY_START observer on the given code objects; removed on cleanup."""
    tool = next(k for k in range(6) if sys.monitoring.get_tool(k) is None)
    sys.monitoring.use_tool_id(tool, label)
    sys.monitoring.register_callback(tool, sys.monitoring.events.PY_START, callback)
    for code in codes:
        sys.monitoring.set_local_events(tool, code, sys.monitoring.events.PY_START)
    closed = []

    def close():
        if closed:
            return
        closed.append(True)
        for code in codes:
            sys.monitoring.set_local_events(tool, code, 0)
        sys.monitoring.register_callback(tool, sys.monitoring.events.PY_START, None)
        sys.monitoring.free_tool_id(tool)
    case.addCleanup(close)
    return close


@unittest.skipUnless(mixed.server.activation.fixture.fixtures.HAS_HA, 'actual pinned HA required')
class NativeControlledReloadDurationGapTests(unittest.IsolatedAsyncioTestCase):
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
    _capability = duration.NativeAutomationDurationPrefixRootTests._capability
    _permissions = active.NativeActiveScriptRootTests._permissions
    _review_and_apply = active.NativeActiveScriptRootTests._review_and_apply

    # ----------------------------------------------------------------- helpers
    async def _control_sensor(self, unique_id):
        from homeassistant.helpers.entity_component import DATA_INSTANCES
        control = type(self.producer)()
        control._attr_unique_id = unique_id
        control._attr_name = unique_id.replace('-', ' ')
        control._attr_native_value = 0
        await self.f.hass.data[DATA_INSTANCES]['sensor'].async_add_entities([control])
        await self.f.hass.async_block_till_done()
        return control

    async def _reload(self):
        from homeassistant.core import Context
        hass = self.f.hass
        for domain in ('script', 'automation'):
            await hass.services.async_call(domain, 'reload', {}, blocking=True, context=Context())
        await hass.async_block_till_done()
        await self._flush_documents()

    def _automation(self, unique_id):
        from homeassistant.helpers.entity_component import DATA_INSTANCES
        return next(e for e in self.f.hass.data[DATA_INSTANCES]['automation'].entities
                    if e.unique_id == unique_id)

    def _effects(self, hass):
        """Read-only census of registry/source mutation API calls."""
        codes = (self.module('native_source_handoff').NativeSourceHandoff.mutate.__code__,
                 self.module('native_registry').NativeRegistryIO.mutate.__code__)
        effects = []

        def start(code, offset, depth=1):
            actor = sys._getframe(depth).f_locals.get('self')
            if getattr(actor, 'hass', None) is hass:
                effects.append(code.co_qualname)
        return effects, codes, start

    def _assert_untouched(self, runtime, mapping, uuids, original, physical):
        hass, root = self.f.hass, self.f.root
        self.assertFalse(runtime.reviews)
        self.assertFalse(runtime.operation_lock.locked())
        for old, new in mapping.items():
            self.assertIs(hass.states.get(old), physical[old])
            self.assertIsNone(hass.states.get(new))
            self.assertEqual(self.f.entity.async_get(old).id, uuids[old])
            self.assertIsNone(self.f.entity.async_get(new))
        for name, content in original.items():
            self.assertEqual((root / name).read_bytes(), content)

    async def _pending_refusal(self, *, automations, timers, stimulus, multiple=False,
                               during_review=None, observe_pending=True):
        """Duration-bearing YAML -> review and forward refuse before any effect.

        ``timers`` maps an Automation unique_id to (seconds, event type); each
        is triggered by the first renamed source. Every listed timer must be genuinely pending before the
        attempts, keep its handle/deadline/context, and expire exactly once.
        ``observe_pending=False`` is for shapes the read-only native duration
        census cannot project; their deadline is derived from the stimulus.
        """
        runtime, mapping, uuids, _, original = await self.data(multiple=multiple)
        hass, root = self.f.hass, self.f.root
        olds = list(mapping)
        text = automations
        for index, old in enumerate(olds):
            text = text.replace('<OLD%d>' % index, old)
        (root / 'mixed_automations.yaml').write_text(text)
        (root / 'mixed_scripts.yaml').write_text(
            'mixed_source:\n  variables:\n    source: ' + olds[0] + '\n  sequence:\n'
            '  - event: duration_gap_script\n    event_data:\n      value: "{{ states(source) }}"\n')
        await self._reload()
        for name in ('mixed_automations.yaml', 'mixed_scripts.yaml'):
            original[name] = (root / name).read_bytes()
        timers = {key: (olds[0], seconds, event) for key, (seconds, event) in timers.items()}
        fired = {key: [] for key in timers}
        for key, (_, _, event) in timers.items():
            self.addCleanup(hass.bus.async_listen(event, fired[key].append))
        entities = {key: self._automation(key) for key in timers}
        owners = {key: (e.action_script, e._trigger_config, e._async_detach_triggers)
                  for key, e in entities.items()}
        begin = hass.loop.time()
        await stimulus()
        await hass.async_block_till_done()
        physical = {old: hass.states.get(old) for old in mapping}
        images = {}
        if observe_pending:
            cap = await self._capability()
            for key, (entity_id, _, _) in timers.items():
                saved = tuple(p for p in cap.pending(cap.capture(entities[key]))[0] if p['key'] == entity_id)
                self.assertEqual(len(saved), 1, key)
                handle = saved[0]['handle']
                images[key] = (handle, handle.when(), handle._context)
        else:
            for key, (_, seconds, _) in timers.items():
                images[key] = (None, begin + seconds, None)
        self.assertEqual(fired, {key: [] for key in timers})
        effects, codes, start = self._effects(hass)
        hooks = [] if during_review is None else [during_review(hass, images, fired)]
        def observe(code, offset):
            for hooked, callback in hooks:
                if code is hooked:
                    callback(code)
            if code in codes:
                start(code, offset, 2)
        close = _monitor(self, codes + tuple(code for code, _ in hooks), observe,
                         'controlled duration gap census')

        async def refresh():
            self.assertTrue(runtime.operation_lock.locked())
        refusals = []
        try:
            for attempt in ('review', 'forward'):
                with self.assertRaises(self.module('transaction').Refused) as caught:
                    if attempt == 'review':
                        await runtime.native_yaml_prepare(hass, mapping, actor_id='duration-gap-admin',
                            guard=lambda: None, refresh=refresh)
                    else:
                        await runtime.native_forward(hass, mapping, guard=lambda: None, refresh=refresh)
                refusals.append(str(caught.exception))
        finally:
            close()
        self.assertEqual(effects, [], 'No registry/source mutation API')
        self.assertFalse(await runtime.journal.active())
        self._assert_untouched(runtime, mapping, uuids, original, physical)
        for key, entity in entities.items():
            self.assertIs(self._automation(key), entity)
            self.assertEqual((entity.action_script, entity._trigger_config,
                              entity._async_detach_triggers), owners[key])
            handle = images[key][0]
            if handle is not None:
                self.assertEqual((handle, handle.when(), handle._context), images[key])
                self.assertFalse(handle.cancelled())
        return refusals, fired, images, timers

    async def _expire_once(self, fired, images, timers, *, expected):
        hass = self.f.hass
        latest = max(deadline for _, deadline, _ in images.values())
        await asyncio.sleep(max(0, latest - hass.loop.time()) + 0.1)
        await hass.async_block_till_done()
        for key, (entity_id, seconds, _) in timers.items():
            self.assertEqual(len(fired[key]), 1, key)
            data = fired[key][0].data
            self.assertEqual(str(data['bound']), entity_id)
            self.assertEqual(str(data['current']), expected)
            self.assertEqual(float(data['seconds']), seconds)

    @staticmethod
    def _yaml(unique_id, entity_id, for_yaml, event):
        return ('- id: ' + unique_id + '\n  alias: ' + unique_id + '\n  initial_state: true\n'
                '  triggers:\n  - trigger: state\n    entity_id: ' + entity_id + '\n'
                '    from: "16"\n    to: "17"\n' + for_yaml +
                '  actions:\n  - event: ' + event + '\n    event_data:\n'
                '      bound: "{{ trigger.entity_id }}"\n'
                '      current: "{{ trigger.to_state.state }}"\n'
                '      seconds: "{{ trigger.for.total_seconds() }}"\n')

    # -------------------------------------------------- shape 12 (owner E6)
    async def test_two_duration_automations_sharing_native_callbacks_refuse_and_each_expires_once(self):
        """Two pending timers on one source share the native keyed callback list."""
        automations = (self._yaml('mixed_source', '<OLD0>', '    for: {seconds: 6}\n', 'duration_gap_a')
                       + self._yaml('duration_twin', '<OLD0>', '    for: {seconds: 7}\n', 'duration_gap_b'))

        async def stimulus():
            await self.stimulus(16)
            await self.stimulus(17)
        refusals, fired, images, timers = await self._pending_refusal(
            automations=automations, stimulus=stimulus,
            timers={'mixed_source': (6, 'duration_gap_a'), 'duration_twin': (7, 'duration_gap_b')})
        self.assertEqual(refusals, [REFUSED] * 2)
        # Both registrations stay in the same native keyed callback list.
        old = next(iter(timers.values()))[0]
        from homeassistant.helpers import event as event_helper
        callbacks = self.f.hass.data[event_helper._KEYED_TRACK_STATE_CHANGE.key].callbacks[old]
        self.assertGreaterEqual(len(callbacks), 2)
        await self._expire_once(fired, images, timers, expected='17')

    # -------------------------------------------------- shape 13 (owner E6)
    async def test_duration_template_on_second_renamed_entity_refuses_and_expires_once(self):
        """``for:`` depends on a different renamed entity than its trigger."""
        automations = self._yaml('mixed_source', '<OLD0>',
            '    for: "{{ 4 + states(\'<OLD1>\')|int * 0 }}"\n', 'duration_gap_a')

        async def stimulus():
            await self.stimulus(16)
            await self.stimulus(17)
        refusals, fired, images, timers = await self._pending_refusal(
            automations=automations, stimulus=stimulus, multiple=True, observe_pending=False,
            timers={'mixed_source': (4, 'duration_gap_a')})
        self.assertEqual(refusals, [REFUSED] * 2)
        await self._expire_once(fired, images, timers, expected='17')

    # ------------------------------------------------------- gap 2 (owner E6)
    async def test_pending_duration_becomes_ready_and_fires_during_review_preparation(self):
        """The native timer becomes due inside Review preparation and fires there."""
        automations = self._yaml('mixed_source', '<OLD0>', '    for: {seconds: 2}\n', 'duration_gap_a')
        state = {'blocked': 0.0, 'during': None}

        def during_review(hass, images, fired):
            capture = self.module('mixed_yaml_runtime').MixedYAMLConsumers.capture.__code__

            def hook(code):
                if state['during'] is not None:
                    return
                handle = images['mixed_source'][0]
                # Block the loop (read-only) until the deadline passed, so the
                # handle is due while Review is between its native reads; it
                # runs at the first await of consumer capture.
                begin = time.monotonic()
                while hass.loop.time() <= handle.when() + 0.05:
                    time.sleep(0.01)
                state['blocked'] = time.monotonic() - begin
                state['during'] = len(fired['mixed_source'])
            return capture, hook

        async def stimulus():
            await self.stimulus(16)
            await self.stimulus(17)
        refusals, fired, images, timers = await self._pending_refusal(
            automations=automations, stimulus=stimulus,
            timers={'mixed_source': (2, 'duration_gap_a')}, during_review=during_review)
        print('DURATION_GAP_REVIEW_READY ' + json.dumps(
            {'refusals': refusals, 'blocked_s': round(state['blocked'], 3),
             'fired_before_ready': state['during'], 'fired_after': len(fired['mixed_source'])}))
        self.assertIsNotNone(state['during'], 'Review reached consumer capture')
        self.assertEqual(state['during'], 0, 'not yet fired when it became ready')
        # The ready handle ran inside the Review operation; Review still
        # refuses at the strict qualification and no effect happened.
        self.assertEqual(refusals[0], REFUSED)
        self.assertEqual(refusals[1], REFUSED)
        await self.f.hass.async_block_till_done()
        self.assertEqual(len(fired['mixed_source']), 1)
        data = fired['mixed_source'][0].data
        self.assertEqual((str(data['current']), float(data['seconds'])), ('17', 2))
        await asyncio.sleep(2.5)
        await self.f.hass.async_block_till_done()
        self.assertEqual(len(fired['mixed_source']), 1, 'no second expiry')

    # ------------------------------------------- gap 3 / KONTRAKT for: check
    async def _unrelated_control(self, for_yaml):
        runtime, mapping, uuids, _, original = await self.data()
        hass, root = self.f.hass, self.f.root
        control = await self._control_sensor('duration-gap-unrelated-control')
        path = root / 'mixed_automations.yaml'
        path.write_text(path.read_text() +
            '- id: duration_control\n  alias: Unrelated duration control\n  initial_state: true\n'
            '  triggers:\n  - trigger: state\n    entity_id: ' + control.entity_id + '\n'
            '    to: "2"\n' + for_yaml +
            '  actions:\n  - event: duration_control_result\n    event_data:\n'
            '      current: "{{ trigger.to_state.state }}"\n')
        await self._reload()
        original[path.name] = path.read_bytes()
        controls = []
        self.addCleanup(hass.bus.async_listen('duration_control_result', controls.append))
        return runtime, mapping, uuids, original, control, controls

    async def test_unrelated_pending_duration_automation_refuses_controlled_review_and_expires_once(self):
        """KONTRAKT 'Do sprawdzenia przed odbiorem 5.0.0': an Automation that does
        not reference any renamed entity, with a pending ``for:`` timer, blocks
        the controlled reload of the affected Automation before any effect."""
        runtime, mapping, uuids, original, control, controls = await self._unrelated_control(
            # Review can take several seconds on busy CI. Keep a real native
            # timer pending with room for it, then let it expire naturally.
            '    for: {seconds: 60}\n')
        hass = self.f.hass
        reloads = []
        self.addCleanup(hass.bus.async_listen('call_service', lambda event: reloads.append(event)
            if event.data.get('domain') == 'automation' and event.data.get('service') == 'reload'
            else None))
        await self.stimulus(17)
        entity = self._automation('duration_control')
        owners = (entity.action_script, entity._trigger_config, entity._async_detach_triggers)
        for value in (1, 2):
            control._attr_native_value = value
            control.async_write_ha_state()
        await hass.async_block_till_done()
        cap = await self._capability()
        saved = tuple(p for p in cap.pending(cap.capture(entity))[0] if p['key'] == control.entity_id)
        self.assertEqual(len(saved), 1)
        handle = saved[0]['handle']
        image = (handle, handle.when(), handle._context)
        physical = {old: hass.states.get(old) for old in mapping}
        effects, codes, start = self._effects(hass)
        close = _monitor(self, codes, start, 'unrelated duration census')

        async def refresh():
            self.assertTrue(runtime.operation_lock.locked())
        try:
            with self.assertRaises(self.module('transaction').Refused) as caught:
                await runtime.native_yaml_prepare(hass, mapping, actor_id='duration-gap-admin',
                    guard=lambda: None, refresh=refresh)
        finally:
            close()
        print('DURATION_GAP_UNRELATED_FOR ' + json.dumps({'refusal': str(caught.exception)}))
        self.assertEqual(str(caught.exception), REFUSED)
        self.assertEqual(effects, [])
        self.assertFalse(await runtime.journal.active())
        self._assert_untouched(runtime, mapping, uuids, original, physical)
        self.assertIs(self._automation('duration_control'), entity)
        self.assertEqual((entity.action_script, entity._trigger_config, entity._async_detach_triggers), owners)
        self.assertEqual((handle, handle.when(), handle._context), image)
        self.assertFalse(handle.cancelled())
        self.assertGreater(handle.when(), hass.loop.time(), 'timer must still be pending after review')
        self.assertEqual(controls, [])
        self.assertEqual(reloads, [])
        await asyncio.sleep(max(0, handle.when() - hass.loop.time()) + 0.1)
        await hass.async_block_till_done()
        self.assertEqual([str(e.data['current']) for e in controls], ['2'])

    async def _unrelated_shape_review(self, shape):
        """Review only: an unrelated Automation of the given shape, no timer."""
        runtime, mapping, uuids, _, original = await self.data()
        hass, root = self.f.hass, self.f.root
        path = root / 'mixed_automations.yaml'
        path.write_text(path.read_text() + shape)
        await self._reload()
        original[path.name] = path.read_bytes()
        await self.stimulus(17)
        physical = {old: hass.states.get(old) for old in mapping}
        effects, codes, start = self._effects(hass)
        close = _monitor(self, codes, start, 'unrelated shape census')
        try:
            with self.assertRaises(self.module('transaction').Refused) as caught:
                await runtime.native_yaml_prepare(hass, mapping, actor_id='duration-gap-admin',
                    guard=lambda: None, refresh=self._locked(runtime))
        finally:
            close()
        self.assertEqual(effects, [])
        self.assertFalse(await runtime.journal.active())
        self._assert_untouched(runtime, mapping, uuids, original, physical)
        return str(caught.exception)

    async def test_unrelated_automation_with_condition_refuses_controlled_review(self):
        """Code-level scope of the runtime projection: every enabled Automation,
        not only the affected one, must have no conditions (except Core 2026.11.1)."""
        from homeassistant.const import __version__
        if __version__ in ('2026.11.1', '2026.11.3') + CORE_12:
            self.skipTest('Core 2026.11.1 projects ConditionsChecker conditions')
        code = await self._unrelated_shape_review(
            '- id: unrelated_condition\n  alias: Unrelated condition\n  initial_state: true\n'
            '  triggers:\n  - trigger: event\n    event_type: unrelated_condition_event\n'
            '  conditions:\n  - condition: template\n    value_template: "{{ true }}"\n'
            '  actions:\n  - event: unrelated_condition_result\n')
        print('DURATION_GAP_UNRELATED_CONDITION ' + json.dumps({'refusal': code}))
        self.assertEqual(code, 'controlled_automation_scope_unsupported')

    async def test_unrelated_time_pattern_automation_refuses_controlled_review(self):
        """Only state (without for:) and event triggers are projected."""
        code = await self._unrelated_shape_review(
            '- id: unrelated_time\n  alias: Unrelated time pattern\n  initial_state: true\n'
            '  triggers:\n  - trigger: time_pattern\n    hours: "/5"\n'
            '  actions:\n  - event: unrelated_time_result\n')
        print('DURATION_GAP_UNRELATED_TIME_PATTERN ' + json.dumps({'refusal': code}))
        self.assertEqual(code, REFUSED)

    async def test_unrelated_state_automation_survives_controlled_apply_and_inverse(self):
        """Without ``for:`` the unrelated Automation is admitted; its native
        entity, triggers and behaviour are unchanged by apply and inverse."""
        runtime, mapping, uuids, original, control, controls = await self._unrelated_control('')
        hass = self.f.hass
        await self.stimulus(17)
        entity = self._automation('duration_control')
        owners = (entity.action_script, entity._trigger_config, entity._async_detach_triggers)

        async def refresh():
            self.assertTrue(runtime.operation_lock.locked())
        result, _ = await self._review_and_apply(runtime, mapping, refresh, lambda: None)
        after_apply = self._automation('duration_control')
        inverse = await runtime.native_yaml_reverse(hass, result['operation_id'], result['fingerprint'],
            guard=lambda: None, refresh=refresh)
        self.assertEqual(inverse['state'], 'rolled_back')
        after_inverse = self._automation('duration_control')
        print('DURATION_GAP_UNRELATED_IDENTITY ' + json.dumps({
            'same_entity_after_apply': after_apply is entity,
            'same_entity_after_inverse': after_inverse is entity,
            'same_detach_after_inverse': after_inverse._async_detach_triggers is owners[2]}))
        for name, content in original.items():
            self.assertEqual((self.f.root / name).read_bytes(), content)
        for old in mapping:
            self.assertEqual(self.f.entity.async_get(old).id, uuids[old])
        self.assertEqual(controls, [])
        for value in (1, 2):
            control._attr_native_value = value
            control.async_write_ha_state()
        await hass.async_block_till_done()
        self.assertEqual([str(e.data['current']) for e in controls], ['2'])

    # ------------------------------------------------------- gap 1 (owner E6)
    async def test_native_wait_released_during_apply_effects_completes_at_most_once(self):
        """A queued Automation wait released while apply is inside its
        registry/source effects: apply completes, no duplicate action, the
        reviewed reload stops what is left, and the inverse restores."""
        from homeassistant.core import Context
        runtime, mapping, uuids, _, original = await self.data()
        hass, root = self.f.hass, self.f.root
        old, new = next(iter(mapping.items()))
        control = await self._control_sensor('duration-gap-wait-control')
        (root / 'mixed_scripts.yaml').write_text('mixed_source:\n  sequence:\n  - event: gap_unused_script\n')
        path = root / 'mixed_automations.yaml'
        path.write_text('- id: mixed_source\n  alias: Gap queued automation\n'
            '  initial_state: true\n  mode: queued\n  max: 4\n  triggers:\n'
            '  - trigger: state\n    entity_id: ' + control.entity_id + '\n'
            '  actions:\n  - sequence:\n    - wait_for_trigger:\n'
            '      - trigger: event\n        event_type: gap_release\n'
            '      timeout: "00:05:00"\n      continue_on_timeout: false\n'
            '    - event: gap_result\n      event_data:\n'
            '        token: "{{ trigger.to_state.state }}"\n'
            '        value: "{{ states(' + repr(old) + ') }}"\n')
        await self._reload()
        for name in ('mixed_automations.yaml', 'mixed_scripts.yaml'):
            original[name] = (root / name).read_bytes()
        await self.stimulus(17)
        entity = self._automation('mixed_source')
        script = entity.action_script
        results, releases = [], []
        self.addCleanup(hass.bus.async_listen('gap_result', results.append))
        self.addCleanup(hass.bus.async_listen('gap_release', releases.append))
        for number in (1, 2):
            control._attr_native_value = number
            control.async_write_ha_state()
            await active._until(lambda: len(script._runs) == number)
        child = await active._until(lambda: script._sequence_scripts.get(0))
        run = await active._until(lambda: child._runs[0] if child._runs else None)
        await active._until(lambda: active._wait_snapshot(run))
        codes = (self.module('native_source_handoff').NativeSourceHandoff.mutate.__code__,
                 self.module('native_registry').NativeRegistryIO.mutate.__code__)
        phase = {'apply': False, 'scheduled': None}

        def start(code, offset):
            actor = sys._getframe(1).f_locals.get('self')
            if (phase['apply'] and phase['scheduled'] is None
                    and getattr(actor, 'hass', None) is hass):
                phase['scheduled'] = code.co_qualname
                # Thread-safe: the effect may run on the loop or a worker.
                hass.loop.call_soon_threadsafe(hass.bus.async_fire, 'gap_release')
        close = _monitor(self, codes, start, 'release during apply effects')
        review = await runtime.native_yaml_prepare(hass, mapping, actor_id='duration-gap-admin',
            guard=lambda: None, refresh=self._locked(runtime))
        waits.assert_controlled_reload(self, runtime, runtime.reviews[review['operation_id']].plan)
        self.assertIsNone(phase['scheduled'], 'Review has no registry/source effect')
        released_during = []
        self.addCleanup(hass.bus.async_listen('gap_release',
            lambda event: released_during.append(not phase['done'])))
        phase['apply'], phase['done'] = True, False
        try:
            result = await runtime.native_yaml_apply(hass, review['operation_id'], review['fingerprint'],
                actor_id='duration-gap-admin', guard=lambda: None, refresh=self._locked(runtime))
            phase['done'] = True
        finally:
            close()
        try:
            await hass.async_block_till_done()
            print('DURATION_GAP_WAIT_RELEASE ' + json.dumps({
                'effect': phase['scheduled'], 'released_during_apply': released_during,
                'results': [(str(e.data['token']), str(e.data['value'])) for e in results],
                'state': result['state']}))
            self.assertIsNotNone(phase['scheduled'])
            self.assertEqual(released_during, [True], 'the wait was released inside apply')
            self.assertEqual(result['state'], 'applied')
            record = await runtime.journal.load(result['operation_id'])
            self.assertEqual(record.status, 'applied')
            # At most the released first run acted, once; nothing is left running.
            self.assertLessEqual(len(results), 1)
            self.assertTrue(all(str(e.data['token']) == '1' for e in results))
            await active._until(lambda: not script._runs)
            self.assertIsNot(self._automation('mixed_source').action_script, script)
            self.assertEqual(self.f.entity.async_get(new).id, uuids[old])
            before = len(results)
            hass.bus.async_fire('gap_release')
            await hass.async_block_till_done()
            self.assertEqual(len(results), before, 'no stopped run resumes')
            inverse = await runtime.native_yaml_reverse(hass, result['operation_id'], result['fingerprint'],
                guard=lambda: None, refresh=self._locked(runtime))
            self.assertEqual(inverse['state'], 'rolled_back')
            self.assertEqual(self.f.entity.async_get(old).id, uuids[old])
            self.assertIsNone(self.f.entity.async_get(new))
            for name, content in original.items():
                self.assertEqual((root / name).read_bytes(), content)
            restored = self._automation('mixed_source').action_script
            control._attr_native_value = 3
            control.async_write_ha_state()
            await active._until(lambda: len(restored._runs) == 1)
            hass.bus.async_fire('gap_release')
            await active._until(lambda: len(results) == before + 1)
            self.assertEqual((str(results[-1].data['token']), str(results[-1].data['value'])), ('3', '17'))
        finally:
            await self._automation('mixed_source').action_script.async_stop()
            await script.async_stop()
            await hass.services.async_call('automation', 'turn_off',
                {'entity_id': self._automation('mixed_source').entity_id}, blocking=True, context=Context())

    def _locked(self, runtime):
        async def refresh():
            self.assertTrue(runtime.operation_lock.locked())
        return refresh
