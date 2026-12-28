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
