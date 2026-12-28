"""Isolated inverse qualification: current disk, ownership and freshness."""
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from custom_components.ha_entity_renamer import controlled_powercalc_population as population
from custom_components.ha_entity_renamer.transaction import Refused
from custom_components.ha_entity_renamer.powercalc_previous_state_original import PowercalcPreviousOriginalError


def envelope(data):
    return json.dumps({'version': 2, 'minor_version': 1, 'key': 'powercalc_group', 'data': data}).encode()


class TargetTests(unittest.TestCase):
    def test_only_absent_or_exact_owned_target_is_admitted(self):
        owned = {'sensor.old': {'sensor.member': {'state': '1'}}}
        population._check_pss_target('sensor.old', {}, {}, {})
        population._check_pss_target('sensor.old', owned, {}, owned)
        for disk, memory, aliases in ((owned, {}, {}),
                                       ({'sensor.old': {'sensor.member': {'state': '2'}}}, {}, owned),
                                       ({}, {'sensor.old': object()}, {}),
                                       ({}, {'sensor.old': {'foreign': 'changed'}}, owned)):
            with self.subTest(disk=disk, memory=memory), self.assertRaises(Refused):
                population._check_pss_target('sensor.old', disk, memory, aliases)


class InverseTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.raw = envelope({'sensor.new': {'sensor.member': {'state': '1'}}})
        self.closed = False
        self.stale = False
        self.root = (1, 2, 3)
        self.storage = (4, 5, 6)
        case = self
        class Pin:
            def __init__(self, receipt, *, input_state):
                self.root_sig = case.root + (0,)
                self.storage_sig = case.storage + (0,)
            def capture(self): return case.raw, (7, 8, 9)
            def verify(self):
                if case.stale: raise Refused('disk_changed')
            def close(self): case.closed = True
        self.pin_patch = patch('custom_components.ha_entity_renamer.powercalc_previous_state_original._PinnedPSS', Pin)
        self.pin_patch.start()
        self.addCleanup(self.pin_patch.stop)
        async def executor(fn): return fn()
        self.hass = SimpleNamespace(async_add_executor_job=executor)
        self.state = SimpleNamespace(same_evidence=lambda other: other is self.state)
        self.chain = SimpleNamespace(original_receipt=object(), reconstruct_inputs=lambda: self.state)
        self.previous = SimpleNamespace(root_identity=self.root, storage_identity=self.storage,
                                        disk_raw=envelope({'sensor.old': {'old': 'pre-forward'}}))
        self.aliases = {'pss_owned': {}, 'restore_owned': {}}

    async def run_qualification(self):
        return await population.qualify_inverse_population(self.hass, object(), {}, self.previous,
            aliases=self.aliases, chain=self.chain, guard=lambda: None)

    async def test_forward_disk_is_not_reused_for_inverse(self):
        with patch.object(population, 'qualify_population', return_value='qualified') as qualify:
            self.assertEqual(await self.run_qualification(), 'qualified')
        self.assertEqual(qualify.call_args.kwargs['_current_disk'], self.raw)
        self.assertNotEqual(self.raw, self.previous.disk_raw)
        self.assertTrue(self.closed)

    async def test_stale_disk_root_and_journal_are_refused(self):
        for scenario in ('disk', 'root', 'journal'):
            with self.subTest(scenario=scenario):
                self.stale = scenario == 'disk'
                self.root = (99, 2, 3) if scenario == 'root' else self.previous.root_identity
                self.chain.reconstruct_inputs = (lambda: SimpleNamespace(same_evidence=lambda other: False)) if scenario == 'journal' else (lambda: self.state)
                with patch.object(population, 'qualify_population', return_value='qualified'), self.assertRaises(Refused):
                    await self.run_qualification()
                self.assertTrue(self.closed)

    async def test_missing_receipt_and_malformed_disk_are_refused(self):
        self.aliases = None
        with self.assertRaises(Refused): await self.run_qualification()
        self.aliases = {'pss_owned': {}, 'restore_owned': {}}
        self.raw = b'{}'
        with self.assertRaises(PowercalcPreviousOriginalError): await self.run_qualification()
        self.assertTrue(self.closed)
