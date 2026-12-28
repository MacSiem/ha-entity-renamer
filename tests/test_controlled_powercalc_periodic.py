"""Controlled lifecycle must hold the periodic lease through all outcomes."""
import unittest
from unittest.mock import AsyncMock, Mock, patch

from custom_components.ha_entity_renamer.controlled_powercalc_composition import ControlledPowercalcComposition
from custom_components.ha_entity_renamer.native_template_state_server import NativeTemplateStateServer
from custom_components.ha_entity_renamer.powercalc_periodic_lease import PowercalcPeriodicLease
from custom_components.ha_entity_renamer.transaction import Refused


class ControlledPeriodicLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_success_and_exception_release_after_action(self):
        for failure in (False, True):
            with self.subTest(failure=failure):
                root = object.__new__(NativeTemplateStateServer)
                root.composition = object.__new__(ControlledPowercalcComposition)
                root._scope = Mock()
                lease = Mock()
                async def action():
                    self.assertIs(root.controlled_periodic, lease)
                    lease.release.assert_not_called()
                    if failure:
                        raise ValueError('action failed')
                    return 'done'
                with patch.object(PowercalcPeriodicLease, 'prepare_controlled', new=AsyncMock(return_value='prepared')), \
                     patch.object(PowercalcPeriodicLease, 'acquire_controlled', return_value=lease):
                    if failure:
                        with self.assertRaises(ValueError):
                            await root._controlled_periodic_call(action)
                    else:
                        self.assertEqual(await root._controlled_periodic_call(action), 'done')
                lease.release.assert_called_once_with()
                self.assertIsNone(root.controlled_periodic)

    async def test_refusal_prevents_action(self):
        root = object.__new__(NativeTemplateStateServer)
        root.composition = object.__new__(ControlledPowercalcComposition)
        root._scope = Mock()
        action = AsyncMock()
        with patch.object(PowercalcPeriodicLease, 'prepare_controlled', new=AsyncMock(return_value='prepared')), \
             patch.object(PowercalcPeriodicLease, 'acquire_controlled', side_effect=Refused('monitor_unavailable')):
            with self.assertRaises(Refused):
                await root._controlled_periodic_call(action)
        action.assert_not_awaited()


    async def test_primary_exception_survives_uncertain_release(self):
        root = object.__new__(NativeTemplateStateServer)
        root.composition = object.__new__(ControlledPowercalcComposition)
        root._scope = Mock()
        lease = Mock()
        lease.release.side_effect = Refused('powercalc_periodic_interval_release_uncertain')
        async def action():
            raise ValueError('primary failure')
        with patch.object(PowercalcPeriodicLease, 'prepare_controlled', new=AsyncMock(return_value='prepared')), \
             patch.object(PowercalcPeriodicLease, 'acquire_controlled', return_value=lease):
            with self.assertRaisesRegex(ValueError, 'primary failure') as caught:
                await root._controlled_periodic_call(action)
        self.assertTrue(any('interval_release_uncertain' in note for note in caught.exception.__notes__))


class ControlledPeriodicReleaseTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import asyncio
        import contextvars
        import sys
        import types
        self.loop = asyncio.get_running_loop()
        self.context_var = contextvars.ContextVar('periodic_release_test')
        self.context_var.set('original')
        self.context = contextvars.copy_context()
        self.context_var.set('current')
        self.deadline = self.loop.time() + 300
        self.callback = lambda: None
        self.original = self.loop.call_at(self.deadline, self.callback, context=self.context)
        self.original.cancel()
        self.core = types.ModuleType('homeassistant.core')
        self.core.CoreState = types.SimpleNamespace(running=object())
        self.modules = patch.dict(sys.modules, {'homeassistant': types.ModuleType('homeassistant'),
                                                'homeassistant.core': self.core})
        self.modules.start()
        self.tool = next(i for i in range(6) if sys.monitoring.get_tool(i) is None)
        sys.monitoring.use_tool_id(self.tool, 'renamer.powercalc_periodic')
        self.store = object()
        self.hass = types.SimpleNamespace(state=self.core.CoreState.running,
                                          data={'powercalc_group_storage': self.store})
        self.action = object()
        self.tracker = types.SimpleNamespace(hass=self.hass, action=self.action,
            _run_job=types.SimpleNamespace(target=self.action), _timer_handle=self.original)
        self.lease = object.__new__(PowercalcPeriodicLease)
        for name, value in dict(owner=asyncio.current_task(), loop=self.loop, closed=False,
                poisoned=False, controlled_root=object(), scope=None, hass=self.hass,
                tracker=self.tracker, handle=self.original, action=self.action, store=self.store,
                tool=self.tool, proof=(((), ()), ((), ())), refs=(), vrefs=(),
                deadline=self.deadline, callback=self.callback, args=(), context=self.context,
                controlled_binding_check=lambda: None, controlled_preparation=None).items():
            setattr(self.lease, name, value)
        def refused():
            raise Refused('transaction_revoked')
        self.lease.owner_check = refused

    async def asyncTearDown(self):
        import sys
        handle = self.tracker._timer_handle
        if handle is not self.original:
            handle.cancel()
        if sys.monitoring.get_tool(self.tool) == 'renamer.powercalc_periodic':
            sys.monitoring.free_tool_id(self.tool)
        self.modules.stop()

    async def test_revoked_transaction_restores_original_deadline_and_context(self):
        import asyncio
        self.lease.owner = asyncio.current_task()
        with self.assertRaisesRegex(Refused, 'transaction_revoked'):
            self.lease.release()
        restored = self.tracker._timer_handle
        self.assertIsNot(restored, self.original)
        self.assertEqual(restored.when(), self.deadline)
        self.assertEqual(restored._context.get(self.context_var), 'original')
        self.assertIs(restored._callback, self.callback)

    async def test_foreign_timer_is_untouched_and_uncertainty_reported(self):
        import asyncio
        self.lease.owner = asyncio.current_task()
        foreign = self.loop.call_at(self.deadline + 1, self.callback)
        self.tracker._timer_handle = foreign
        with self.assertRaisesRegex(Refused, 'transaction_revoked') as caught:
            self.lease.release()
        self.assertIs(self.tracker._timer_handle, foreign)
        self.assertFalse(foreign.cancelled())
        self.assertTrue(any('release uncertain' in note for note in caught.exception.__notes__))

    async def test_real_flush_permits_only_shielded_effect_and_revokes_on_failure(self):
        import asyncio
        import types
        from custom_components.ha_entity_renamer.helper_persistence import NativeHelperPersistence
        from custom_components.ha_entity_renamer.powercalc_periodic_lease import _PeriodicPreparation
        root = object.__new__(NativeTemplateStateServer)
        root.task, root.bound, root.closed = asyncio.current_task(), True, False
        root.chain = types.SimpleNamespace(writable=True)
        root.composition, root.powercalc_population = object(), object()
        root.hass, root._scope = self.hass, lambda: None
        root.hass.loop = self.loop
        self.lease.owner, self.lease.controlled_root = root.task, root
        root.controlled_periodic = self.lease
        prep = _PeriodicPreparation(self.hass, object(), (), (), (((), ()), ((), ())))
        prep.controlled_root, prep.controlled_owner, prep.controlled_used = root, root.task, False
        prep.controlled_chain, prep.controlled_composition = root.chain, root.composition
        prep.controlled_population, prep.controlled_effect_task = root.powercalc_population, None
        prep.vendor = types.SimpleNamespace(bindings=lambda: None, classes={'PreviousStateStore': type(self.store)})
        with patch.object(PowercalcPeriodicLease, '_acquire_native', side_effect=lambda *a, **k: a[5]):
            owner_check = PowercalcPeriodicLease.acquire_controlled(root, prep, guard=lambda: None)
        self.lease.owner_check, self.lease.controlled_preparation = owner_check, prep
        expected = {'identity': {'entry_id': 'one'}}
        persistence = object.__new__(NativeHelperPersistence)
        persistence.lock, persistence.failed = asyncio.Lock(), False
        persistence._identity = lambda: None
        persistence.document = lambda: expected
        persistence.manager = types.SimpleNamespace(_data_to_save=lambda: expected)
        persistence.hass = object()
        persistence.store = types.SimpleNamespace(_write_lock=asyncio.Lock())
        persistence.read = AsyncMock(return_value=expected)
        seen = []
        def guard():
            self.lease.check()
            seen.append(asyncio.current_task())
        guard._controlled_periodic = self.lease
        async def save(_):
            async def foreign():
                with self.assertRaisesRegex(Refused, 'controlled_owner_changed'):
                    guard()
            await asyncio.create_task(foreign())
        persistence.store.async_save = save
        with patch('custom_components.ha_entity_renamer.helper_persistence.read_entry', return_value=expected):
            self.assertEqual(await persistence.flush(expected, guard), expected)
            self.assertTrue(any(task is not root.task for task in seen))
            self.assertIsNone(prep.controlled_effect_task)
            async def slow(_):
                await asyncio.sleep(0.01)
            persistence.store.async_save = slow
            self.loop.call_soon(root.task.cancel)
            with self.assertRaises(asyncio.CancelledError):
                await persistence.flush(expected, guard)
            self.assertIsNone(prep.controlled_effect_task)
            persistence.failed = False
            async def failed(_):
                raise ValueError('save failed')
            persistence.store.async_save = failed
            with self.assertRaisesRegex(ValueError, 'save failed'):
                await persistence.flush(expected, guard)
            self.assertIsNone(prep.controlled_effect_task)
        self.lease.release()

    async def test_yaml_write_drains_owned_child_and_nested_persistence(self):
        import asyncio
        import types
        from custom_components.ha_entity_renamer.helper_persistence import NativeHelperPersistence
        from custom_components.ha_entity_renamer.native_template_mixed_state_yaml import _ControlledPowercalcYAMLHooks
        from custom_components.ha_entity_renamer.powercalc_periodic_lease import _PeriodicPreparation
        from custom_components.ha_entity_renamer.transaction import Position
        from custom_components.ha_entity_renamer.yaml_transaction import YAMLTransactionAdapter

        root = object.__new__(NativeTemplateStateServer)
        root.task, root.bound, root.closed = asyncio.current_task(), True, False
        root.chain = types.SimpleNamespace(writable=True)
        root.composition, root.powercalc_population = object(), object()
        root.hass, root._scope = self.hass, lambda: None
        root.hass.loop = self.loop
        self.lease.owner, self.lease.controlled_root = root.task, root
        root.controlled_periodic = self.lease
        prep = _PeriodicPreparation(self.hass, object(), (), (), (((), ()), ((), ())))
        prep.controlled_root, prep.controlled_owner, prep.controlled_used = root, root.task, False
        prep.controlled_chain, prep.controlled_composition = root.chain, root.composition
        prep.controlled_population, prep.controlled_effect_task = root.powercalc_population, None
        prep.vendor = types.SimpleNamespace(bindings=lambda: None, classes={'PreviousStateStore': type(self.store)})
        with patch.object(PowercalcPeriodicLease, '_acquire_native', side_effect=lambda *a, **k: a[5]):
            owner_check = PowercalcPeriodicLease.acquire_controlled(root, prep, guard=lambda: None)
        self.lease.owner_check, self.lease.controlled_preparation = owner_check, prep
        expected = {'identity': {'entry_id': 'one'}}
        persistence = object.__new__(NativeHelperPersistence)
        persistence.lock, persistence.failed = asyncio.Lock(), False
        persistence._identity = lambda: None
        persistence.document = lambda: expected
        persistence.manager = types.SimpleNamespace(_data_to_save=lambda: expected)
        persistence.hass = object()
        persistence.store = types.SimpleNamespace(_write_lock=asyncio.Lock())
        persistence.read = AsyncMock(return_value=expected)
        def guard():
            self.lease.check()
        guard._controlled_periodic = self.lease
        async def executor(fn, *args):
            return fn(*args)
        adapter = object.__new__(YAMLTransactionAdapter)
        adapter.hass = types.SimpleNamespace(async_add_executor_job=executor)
        hooks = object.__new__(_ControlledPowercalcYAMLHooks)
        hooks.adapter = types.SimpleNamespace(handoff=types.SimpleNamespace(root=root))
        hooks.assert_sources, hooks.checkpoint = Mock(), AsyncMock()
        hooks.settle_reload = AsyncMock()
        change = types.SimpleNamespace(files=(), receipt=types.SimpleNamespace(changed_domains=()))
        seen = []
        async def save(_):
            guard()
            self.assertIsNot(asyncio.current_task(), prep.controlled_lifecycle_task)
            async def foreign():
                with self.assertRaisesRegex(Refused, 'controlled_owner_changed'):
                    guard()
                with self.assertRaisesRegex(Refused, 'controlled_effect_task_required'):
                    self.lease.allow_persistence_task(asyncio.current_task())
            await asyncio.create_task(foreign())
            await asyncio.sleep(0.01)
            seen.append('drained')
        persistence.store.async_save = save
        async def activate():
            guard()
            self.assertIs(asyncio.current_task(), prep.controlled_lifecycle_task)
            await persistence.flush(expected, guard)
        hooks.activate = activate
        with patch('custom_components.ha_entity_renamer.helper_persistence.read_entry', return_value=expected):
            for reverse in (False, True):
                hooks.runtime_position = AsyncMock(return_value=Position.BEFORE if reverse else Position.AFTER)
                await adapter._write(change, guard, reverse=reverse, _trusted_hooks=hooks)
                self.assertIsNone(prep.controlled_effect_task)
                self.assertIsNone(prep.controlled_lifecycle_task)
            async def cancelling_save(value):
                self.loop.call_soon(root.task.cancel)
                await save(value)
            persistence.store.async_save = cancelling_save
            with self.assertRaises(asyncio.CancelledError):
                await adapter._write(change, guard, reverse=False, _trusted_hooks=hooks)
            self.assertEqual(seen, ['drained', 'drained', 'drained'])
            self.assertIsNone(prep.controlled_effect_task)
            self.assertIsNone(prep.controlled_lifecycle_task)
            async def refused():
                guard()
                raise Refused('activation_refused')
            hooks.activate = refused
            with self.assertRaisesRegex(Refused, 'activation_refused'):
                await adapter._write(change, guard, reverse=False, _trusted_hooks=hooks)
            self.assertIsNone(prep.controlled_lifecycle_task)
        self.lease.release()

    async def test_real_energy_forward_and_inverse_guard_the_exact_effect_task(self):
        import asyncio
        import types
        from custom_components.ha_entity_renamer.energy_native import NativeEnergy, EnergySnapshot, PreparedEnergy, revision
        from custom_components.ha_entity_renamer.powercalc_periodic_lease import _PeriodicPreparation
        root = object.__new__(NativeTemplateStateServer)
        root.task, root.bound, root.closed = asyncio.current_task(), True, False
        root.chain = types.SimpleNamespace(writable=True)
        root.composition, root.powercalc_population = object(), object()
        root.hass, root._scope = self.hass, lambda: None
        root.hass.loop = self.loop
        self.lease.owner, self.lease.controlled_root = root.task, root
        root.controlled_periodic = self.lease
        prep = _PeriodicPreparation(self.hass, object(), (), (), (((), ()), ((), ())))
        prep.controlled_root, prep.controlled_owner, prep.controlled_used = root, root.task, False
        prep.controlled_chain, prep.controlled_composition = root.chain, root.composition
        prep.controlled_population, prep.controlled_effect_task = root.powercalc_population, None
        prep.vendor = types.SimpleNamespace(bindings=lambda: None, classes={'PreviousStateStore': type(self.store)})
        with patch.object(PowercalcPeriodicLease, '_acquire_native', side_effect=lambda *a, **k: a[5]):
            owner_check = PowercalcPeriodicLease.acquire_controlled(root, prep, guard=lambda: None)
        self.lease.owner_check, self.lease.controlled_preparation = owner_check, prep
        energy = object.__new__(NativeEnergy)
        energy._lock, energy._failed, energy._b3 = asyncio.Lock(), False, False
        energy.allow_generated_costs, energy.hass = False, self.hass
        first = {'energy_sources': [], 'device_consumption': [{'stat_consumption': 'sensor.old'}]}
        second = {'energy_sources': [], 'device_consumption': [{'stat_consumption': 'sensor.new'}]}
        manager = types.SimpleNamespace(data=first)
        energy.manager, energy._settled = manager, lambda: None
        async def read():
            return EnergySnapshot(manager.data, revision(manager.data), None)
        energy.read = read
        seen = []
        def guard():
            self.lease.check()
            seen.append(asyncio.current_task())
        guard._controlled_periodic = self.lease
        async def update(value):
            async def foreign():
                with self.assertRaisesRegex(Refused, 'controlled_owner_changed'):
                    guard()
            await asyncio.create_task(foreign())
            manager.data = value
        manager.async_update = update
        energy._store = types.SimpleNamespace(async_save=AsyncMock())
        for target in (second, first):
            before = await read()
            await energy.write(PreparedEnergy(before, target, revision(target)), guard)
            self.assertEqual(manager.data, target)
            self.assertIsNone(prep.controlled_effect_task)
        self.assertTrue(any(task is not root.task for task in seen))
        async def revoke(value):
            root.chain.writable = False
            manager.data = value
        manager.async_update = revoke
        with self.assertRaisesRegex(Refused, 'controlled_owner_changed'):
            await energy.write(PreparedEnergy(await read(), second, revision(second)), guard)
        self.assertIsNone(prep.controlled_effect_task)
        root.chain.writable, energy._failed, manager.data = True, False, first
        async def fail(value):
            raise ValueError('energy update failed')
        manager.async_update = fail
        with self.assertRaisesRegex(ValueError, 'energy update failed'):
            await energy.write(PreparedEnergy(await read(), second, revision(second)), guard)
        self.assertIsNone(prep.controlled_effect_task)
        self.lease.release()
