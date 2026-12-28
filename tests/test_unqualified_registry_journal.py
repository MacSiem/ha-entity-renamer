"""Durability boundaries for the unqualified Core journal, without HA writes."""
import asyncio
from copy import deepcopy
import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('unqualified_registry_journal',
    Path(__file__).resolve().parents[1] / 'custom_components/ha_entity_renamer/unqualified_registry_journal.py')
journal = importlib.util.module_from_spec(spec)
spec.loader.exec_module(journal)


class Disk:
    def __init__(self):
        self.payload = None
        self.fail = False

    async def load(self):
        return deepcopy(self.payload), self.payload is not None

    async def save(self, payload):
        if self.fail:
            # Simulate the write landing without an acknowledgement.
            self.payload = deepcopy(payload)
            raise OSError('uncertain')
        self.payload = deepcopy(payload)


class JournalTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.disk = Disk()
        self.store = journal.UnqualifiedRegistryJournal(self.disk, 'boot1')
        await self.store.initialize()
        self.plan = [{'kind': 'entity', 'identity': 'stable-uuid',
                      'before': {'entity_id': 'light.bed', 'name': None},
                      'after': {'entity_id': 'light.room', 'name': 'Room'}}]
        self.digest = journal.fingerprint('admin', '2026.10.0', self.plan)
        self.observed = [{'kind': 'entity', 'identity': 'stable-uuid',
                          'value': {'entity_id': 'light.room', 'name': 'Room'}}]

    async def create(self):
        await self.store.create_intent('op1', 'admin', '2026.10.0', self.plan, self.digest)

    async def reopen(self):
        reopened = journal.UnqualifiedRegistryJournal(self.disk, 'boot2')
        await reopened.initialize()
        return reopened

    async def test_live_readback_is_not_durable_registry_confirmation(self):
        await self.create()
        self.assertEqual(await self.store.record_live_observation('op1', self.observed),
                         'awaiting_restart_verification')
        with self.assertRaises(ValueError):
            await self.store.verify_after_restart('op1', self.observed)
        same_boot = journal.UnqualifiedRegistryJournal(self.disk, 'boot1')
        await same_boot.initialize()
        with self.assertRaises(ValueError):
            await same_boot.verify_after_restart('op1', self.observed)
        reopened = await self.reopen()
        self.assertEqual(await reopened.verify_after_restart('op1', self.observed), 'applied')
        self.assertEqual((await reopened.status('op1'))['state'], 'applied')
        with self.assertRaises(ValueError):
            await reopened.verify_after_restart('op1', self.observed)

    async def test_restart_with_unfinished_intent_is_unknown_and_blocks_replay(self):
        await self.create()
        reopened = await self.reopen()
        self.assertEqual((await reopened.status('op1'))['state'], 'unknown')
        with self.assertRaises(ValueError):
            await reopened.create_intent('op2', 'admin', '2026.10.0', self.plan, self.digest)
        with self.assertRaises(ValueError):
            await reopened.record_live_observation('op1', self.observed)
        self.assertEqual((await (await self.reopen()).status('op1'))['state'], 'unknown')

    async def test_changed_identity_or_value_after_restart_is_unknown(self):
        for changed in ([{'kind': 'entity', 'identity': 'another-uuid',
                          'value': self.plan[0]['after']}], []):
            disk = Disk()
            store = journal.UnqualifiedRegistryJournal(disk, 'boot1')
            await store.initialize()
            await store.create_intent('op1', 'admin', '2026.10.0', self.plan, self.digest)
            await store.record_live_observation('op1', self.observed)
            reopened = journal.UnqualifiedRegistryJournal(disk, 'boot2')
            await reopened.initialize()
            self.assertEqual(await reopened.verify_after_restart('op1', changed), 'unknown')
            with self.assertRaises(ValueError):
                await reopened.create_intent('op2', 'admin', '2026.10.0', self.plan, self.digest)

    async def test_uncertain_write_poisoned_until_restart_and_never_replayed(self):
        self.disk.fail = True
        with self.assertRaises(OSError):
            await self.create()
        with self.assertRaises(ValueError):
            await self.store.status('op1')
        self.disk.fail = False
        reopened = await self.reopen()
        self.assertEqual((await reopened.status('op1'))['state'], 'unknown')

    async def test_fingerprint_binds_actor_version_and_backup_and_input_is_detached(self):
        for actor, version in (('other', '2026.10.0'), ('admin', '2026.10.1')):
            with self.assertRaises(ValueError):
                await self.store.create_intent('op1', actor, version, self.plan, self.digest)
        await self.create()
        self.plan[0]['before']['name'] = 'foreign change'
        self.assertIsNone((await self.store.status('op1'))['plan'][0]['before']['name'])
        self.disk.payload['operations']['op1']['plan'][0]['before']['name'] = 'tampered'
        with self.assertRaises(ValueError):
            await self.reopen()

    async def test_live_mismatch_is_unknown(self):
        await self.create()
        self.assertEqual(await self.store.record_live_observation('op1', []), 'unknown')
        with self.assertRaises(ValueError):
            await self.store.record_live_observation('op1', self.observed)
