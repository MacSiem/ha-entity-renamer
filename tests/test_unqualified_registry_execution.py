"""Exercise limited execution with real durable state machine and fake public API."""
import asyncio
from copy import deepcopy
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from test_device_info_readd import _fake_core


class Disk:
    def __init__(self):
        self.payload = None
        self.on_save = None

    async def load(self):
        return deepcopy(self.payload), self.payload is not None

    async def save(self, payload):
        self.payload = deepcopy(payload)
        if self.on_save:
            callback, self.on_save = self.on_save, None
            callback()


class EntityRegistry:
    def __init__(self):
        self.rows = {'light.bed': SimpleNamespace(id='uuid1', entity_id='light.bed', name=None)}
        self.calls = 0

    def async_get(self, key):
        return self.rows.get(key)

    def async_update_entity(self, old, **kwargs):
        self.calls += 1
        original = self.rows.pop(old)
        new = kwargs.get('new_entity_id', old)
        result = SimpleNamespace(id=original.id, entity_id=new, name=kwargs['name'])
        self.rows[new] = result
        return result


class Devices:
    def async_get(self, key):
        return None


class ExecutionTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.entities = EntityRegistry()
        self.devices = Devices()
        self.patcher = patch.dict(sys.modules, _fake_core('2026.10.0', self.devices, self.entities))
        self.patcher.start()
        from custom_components.ha_entity_renamer import unqualified_registry_execution as execution
        from custom_components.ha_entity_renamer.unqualified_registry_journal import UnqualifiedRegistryJournal
        self.execution = execution
        self.journal_class = UnqualifiedRegistryJournal
        self.disk = Disk()
        local = self.journal_class(self.disk, 'boot1')
        await local.initialize()
        async def active():
            return ()
        self.runtime = SimpleNamespace(operation_lock=asyncio.Lock(), unqualified_ready=True,
            journal=SimpleNamespace(active=active), unqualified_journal=local, unqualified_reviews={})
        self.hass = SimpleNamespace(loop=SimpleNamespace(time=lambda: 0))
        self.authorized = True

    async def asyncTearDown(self):
        self.patcher.stop()

    def guard(self):
        if not self.authorized:
            raise PermissionError()

    async def refresh(self):
        self.guard()

    async def prepare(self, names=None):
        return await self.execution.prepare(self.hass, self.runtime,
            {'light.bed': 'light.room'}, names or {}, {}, 'admin', '2026.10.0', self.guard, self.refresh)

    async def apply(self, review, *, actor='admin', confirmed=True):
        return await self.execution.apply(self.hass, self.runtime, review['operation_id'],
            review['fingerprint'], actor, '2026.10.0', confirmed, self.guard, self.refresh)

    async def test_confirmation_identity_and_restart_readback(self):
        review = await self.prepare()
        for actor, confirmed in (('admin', False), ('other', True)):
            with self.assertRaises(self.execution.Refused):
                await self.apply(review, actor=actor, confirmed=confirmed)
        self.assertEqual(self.entities.calls, 0)
        result = await self.apply(review)
        self.assertEqual(result['state'], 'awaiting_restart_verification')
        self.assertEqual(self.entities.calls, 1)
        with self.assertRaises(self.execution.Refused):
            await self.apply(review)
        reopened = self.journal_class(self.disk, 'boot2')
        await reopened.initialize()
        self.runtime.unqualified_journal = reopened
        self.runtime.unqualified_ready = False
        await self.execution.verify_started(self.hass, self.runtime)
        self.assertEqual((await reopened.status(review['operation_id']))['state'], 'applied')

    async def test_reverse_restores_none_and_cannot_repeat_after_restart(self):
        review = await self.prepare({'light.bed': 'Room'})
        await self.apply(review)
        reopened = self.journal_class(self.disk, 'boot2')
        await reopened.initialize()
        self.runtime.unqualified_journal = reopened
        await self.execution.verify_started(self.hass, self.runtime)
        reverse = await self.execution.prepare_reverse(self.hass, self.runtime,
            review['operation_id'], review['fingerprint'], 'admin', '2026.10.0', self.guard, self.refresh)
        self.assertEqual(reverse['reverse_of'], review['operation_id'])
        self.assertIsNone(reverse['changes'][0]['fields']['name']['after'])
        with self.assertRaises(self.execution.Refused):
            await self.apply(reverse, confirmed=False)
        outcome = await self.apply(reverse)
        self.assertEqual(outcome['state'], 'awaiting_restart_verification')
        self.assertIsNone(self.entities.async_get('light.bed').name)
        reopened_again = self.journal_class(self.disk, 'boot3')
        await reopened_again.initialize()
        self.runtime.unqualified_journal = reopened_again
        await self.execution.verify_started(self.hass, self.runtime)
        self.assertEqual((await reopened_again.status(reverse['operation_id']))['state'], 'applied')
        self.assertEqual((await reopened_again.status(reverse['operation_id']))['reverse_of'], review['operation_id'])
        with self.assertRaises(self.execution.Refused):
            await self.execution.prepare_reverse(self.hass, self.runtime, review['operation_id'],
                review['fingerprint'], 'admin', '2026.10.0', self.guard, self.refresh)

    async def test_reverse_collision_after_intent_is_unknown_and_blocks_replay(self):
        review = await self.prepare()
        await self.apply(review)
        reopened = self.journal_class(self.disk, 'boot2')
        await reopened.initialize()
        self.runtime.unqualified_journal = reopened
        await self.execution.verify_started(self.hass, self.runtime)
        reverse = await self.execution.prepare_reverse(self.hass, self.runtime,
            review['operation_id'], review['fingerprint'], 'admin', '2026.10.0', self.guard, self.refresh)
        self.disk.on_save = lambda: self.entities.rows.update({'light.bed':
            SimpleNamespace(id='foreign', entity_id='light.bed', name=None)})
        with self.assertRaises(self.execution.OutcomeUnknown):
            await self.apply(reverse)
        self.assertEqual(self.entities.calls, 1)
        self.assertEqual((await reopened.status(reverse['operation_id']))['state'], 'unknown')
        after_restart = self.journal_class(self.disk, 'boot3')
        await after_restart.initialize()
        self.runtime.unqualified_journal = after_restart
        await self.execution.verify_started(self.hass, self.runtime)
        with self.assertRaises(self.execution.Refused):
            await self.execution.prepare_reverse(self.hass, self.runtime, review['operation_id'],
                review['fingerprint'], 'admin', '2026.10.0', self.guard, self.refresh)

    async def test_reverse_refuses_changed_identity_without_effect(self):
        review = await self.prepare()
        await self.apply(review)
        reopened = self.journal_class(self.disk, 'boot2')
        await reopened.initialize()
        self.runtime.unqualified_journal = reopened
        await self.execution.verify_started(self.hass, self.runtime)
        self.entities.rows['light.room'].id = 'foreign'
        with self.assertRaises(self.execution.Refused):
            await self.execution.prepare_reverse(self.hass, self.runtime, review['operation_id'],
                review['fingerprint'], 'admin', '2026.10.0', self.guard, self.refresh)
        self.assertEqual(self.entities.calls, 1)

    async def test_collision_inserted_during_intent_fails_before_native_effect(self):
        review = await self.prepare()
        self.disk.on_save = lambda: self.entities.rows.update({'light.room':
            SimpleNamespace(id='other', entity_id='light.room', name=None)})
        with self.assertRaises(self.execution.OutcomeUnknown):
            await self.apply(review)
        self.assertEqual(self.entities.calls, 0)
        self.assertEqual((await self.runtime.unqualified_journal.status(review['operation_id']))['state'], 'unknown')
        with self.assertRaises(self.execution.Refused):
            await self.prepare()

    async def test_revocation_after_intent_never_calls_native_api(self):
        review = await self.prepare()
        self.disk.on_save = lambda: setattr(self, 'authorized', False)
        with self.assertRaises(PermissionError):
            await self.apply(review)
        self.assertEqual(self.entities.calls, 0)
        reopened = self.journal_class(self.disk, 'boot2')
        await reopened.initialize()
        self.assertEqual((await reopened.status(review['operation_id']))['state'], 'unknown')

class WebsocketFlowTest(unittest.TestCase):
    def test_prepare_confirm_apply_status_and_refuse_replay(self):
        import types
        from unittest.mock import MagicMock
        entities, devices = EntityRegistry(), Devices()
        modules = _fake_core('2026.10.0', devices, entities)
        components = types.ModuleType('homeassistant.components')
        ws = types.ModuleType('homeassistant.components.websocket_api')
        core = types.ModuleType('homeassistant.core')
        ws.websocket_command = lambda schema: lambda f: f
        ws.require_admin = ws.async_response = core.callback = lambda f: f
        components.websocket_api = ws
        modules.update({'voluptuous': MagicMock(), 'homeassistant.components': components,
                        'homeassistant.components.websocket_api': ws, 'homeassistant.core': core})
        saved = {k: v for k, v in sys.modules.items() if k.startswith('custom_components.ha_entity_renamer')}
        try:
            for key in saved:
                del sys.modules[key]
            with patch.dict(sys.modules, modules):
                import custom_components.ha_entity_renamer as backend
                from custom_components.ha_entity_renamer import websocket_api as api
                from custom_components.ha_entity_renamer.unqualified_registry_journal import UnqualifiedRegistryJournal
                async def flow():
                    disk = Disk()
                    local = UnqualifiedRegistryJournal(disk, 'boot1')
                    await local.initialize()
                    async def active():
                        return ()
                    runtime = backend.Runtime('fixture', SimpleNamespace(active=active), object())
                    runtime.unqualified_journal, runtime.unqualified_ready = local, True
                    hass = SimpleNamespace(data={backend.DATA_RUNTIME: runtime},
                                           loop=SimpleNamespace(time=lambda: 0))
                    sent = []
                    connection = SimpleNamespace(user=SimpleNamespace(id='admin'),
                        send_result=lambda _, value: sent.append(('result', value)),
                        send_error=lambda _, code, text: sent.append(('error', code)))
                    async def refresh():
                        pass
                    with patch.object(api, '_recovery_authority', return_value=(lambda: None, refresh)):
                        await api.ws_prepare(hass, connection, {'id': 1, 'entities': [
                            {'entity_id': 'light.bed', 'new_entity_id': 'light.room', 'name': 'Room'}]})
                        self.assertEqual(sent[-1][0], 'result')
                        review = sent[-1][1]
                        binding = {'operation_id': review['operation_id'], 'fingerprint': review['fingerprint']}
                        await api.ws_apply(hass, connection, {'id': 2, **binding})
                        self.assertEqual(sent[-1], ('error', 'apply_refused'))
                        self.assertEqual(entities.calls, 0)
                        await api.ws_apply(hass, connection, {'id': 3, **binding, 'confirm_unqualified': True})
                        self.assertEqual(sent[-1][1]['state'], 'awaiting_restart_verification')
                        self.assertEqual(sent[-1][1]['dependencies']['coverage'][0]['status'], 'NOT_PERFORMED')
                        await api.ws_unqualified_status(hass, connection, {'id': 4})
                        self.assertEqual(sent[-1][1]['operations'][0]['state'], 'awaiting_restart_verification')
                        await api.ws_apply(hass, connection, {'id': 5, **binding, 'confirm_unqualified': True})
                        self.assertEqual(sent[-1], ('error', 'apply_refused'))
                        self.assertEqual(entities.calls, 1)
                        from custom_components.ha_entity_renamer.unqualified_registry_execution import verify_started
                        restarted = UnqualifiedRegistryJournal(disk, 'boot2')
                        await restarted.initialize()
                        runtime.unqualified_journal = restarted
                        runtime.unqualified_reviews = {}  # Browser/session state is gone.
                        await verify_started(hass, runtime)
                        await api.ws_unqualified_status(hass, connection, {'id': 6})
                        history = sent[-1][1]['operations'][0]
                        self.assertTrue(history['reverse_available'])
                        self.assertEqual(history['state'], 'applied')
                        await api.ws_unqualified_reverse_prepare(hass, connection, {'id': 7, **binding})
                        reverse = sent[-1][1]
                        self.assertEqual(reverse['reverse_of'], binding['operation_id'])
                        self.assertIsNone(reverse['changes'][0]['fields']['name']['after'])
                        reverse_binding = {'operation_id': reverse['operation_id'], 'fingerprint': reverse['fingerprint']}
                        await api.ws_apply(hass, connection, {'id': 8, **reverse_binding, 'confirm_unqualified': True})
                        self.assertEqual(sent[-1][1]['state'], 'awaiting_restart_verification')
                        self.assertIsNone(entities.async_get('light.bed').name)
                        await api.ws_unqualified_status(hass, connection, {'id': 9})
                        history = sent[-1][1]['operations']
                        self.assertEqual(len(history), 2)
                        self.assertTrue(any(row['reverse_of'] == binding['operation_id'] for row in history))
                asyncio.run(flow())
        finally:
            for key in list(sys.modules):
                if key.startswith('custom_components.ha_entity_renamer'):
                    del sys.modules[key]
            sys.modules.update(saved)
