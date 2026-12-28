"""Exercise the scene fence and counter wait across native platform discovery."""
import asyncio
import sys
import threading
import types
import unittest
from unittest.mock import patch

from custom_components.ha_entity_renamer.native_empty_scene import NativeEmptySceneFence
from custom_components.ha_entity_renamer.controlled_powercalc_handoff import _await_restored_counters
from custom_components.ha_entity_renamer.transaction import Refused


class SceneDiscoveryIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        homeassistant = types.ModuleType('homeassistant')
        homeassistant.__path__ = []
        core = types.ModuleType('homeassistant.core')
        core.ServiceCall = type('ServiceCall', (), {})
        self.modules = patch.dict(sys.modules, {'homeassistant': homeassistant, 'homeassistant.core': core})
        self.modules.start()
        self.addCleanup(self.modules.stop)
        self.namespace = {'__name__': 'homeassistant.helpers.entity_component'}
        exec('async def async_setup_platform(self, gate, ready):\n ready.set()\n await gate.wait()', self.namespace)
        self.fence = object.__new__(NativeEmptySceneFence)
        self.fence.hass = types.SimpleNamespace(loop=asyncio.get_running_loop())
        self.fence.thread = threading.get_ident()
        self.fence.closed = self.fence.changed = False
        self.fence.removers = []
        self.fence._b2_proof = None
        self.fence.image = ()
        def sample():
            if self.fence._pending():
                raise Refused('native_empty_scene_unverified')
            return ()
        self.fence._sample = sample
        self.gates, self.tasks = [], []

    async def asyncTearDown(self):
        for gate in self.gates:
            gate.set()
        await asyncio.gather(*self.tasks, return_exceptions=True)

    async def platform(self, domain):
        gate, ready = asyncio.Event(), asyncio.Event()
        task = asyncio.create_task(self.namespace['async_setup_platform'](
            types.SimpleNamespace(domain=domain), gate, ready), name='platform loaded ' + domain)
        self.gates.append(gate)
        self.tasks.append(task)
        await ready.wait()
        return gate

    async def test_sensor_discovery_waits_then_checks_before_return(self):
        gate = await self.platform('sensor')
        checks = []
        def check():
            checks.append(gate.is_set())
            self.fence.check()
        async def settle():
            await asyncio.sleep(.03)
            gate.set()
        task = asyncio.create_task(settle())
        try:
            await asyncio.wait_for(_await_restored_counters({'sensor.x': {}}, {'sensor.x'}, asyncio.Event(), check), 1)
            self.assertIn(False, checks)
            self.assertTrue(checks[-1])
        finally:
            await task

    async def test_scene_setup_and_latched_change_refuse_while_sensor_busy(self):
        await self.platform('sensor')
        gate = await self.platform('scene')
        with self.assertRaises(Refused) as err:
            self.fence.check()
        self.assertIs(type(err.exception), Refused)
        gate.set()
        await self.tasks[-1]
        self.fence.changed = True
        with patch.object(self.fence, '_pending', side_effect=AssertionError('latch checked too late')):
            with self.assertRaises(Refused) as err:
                self.fence.check()
            self.assertIs(type(err.exception), Refused)

    async def test_waiter_refuses_scene_setup_during_sensor_discovery(self):
        await self.platform('sensor')
        waiter = asyncio.create_task(_await_restored_counters({}, {'sensor.x'}, asyncio.Event(), self.fence.check))
        await asyncio.sleep(.02)
        await self.platform('scene')
        with self.assertRaises(Refused) as err:
            await asyncio.wait_for(waiter, .5)
        self.assertIs(type(err.exception), Refused)

    async def test_latch_wakes_publication_wait_without_periodic_scope_scans(self):
        scene_changed = asyncio.Event()
        checks = []
        def check():
            checks.append(1)
            self.fence.check()
        waiter = asyncio.create_task(_await_restored_counters(
            {}, {'sensor.x'}, asyncio.Event(), check, scene_changed=scene_changed))
        await asyncio.sleep(.05)
        self.assertEqual(len(checks), 1)
        self.fence.changed = True
        scene_changed.set()
        with self.assertRaises(Refused):
            await asyncio.wait_for(waiter, .5)
        self.assertEqual(len(checks), 2)
