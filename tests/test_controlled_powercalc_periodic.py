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
                controlled_binding_check=lambda: None).items():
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
