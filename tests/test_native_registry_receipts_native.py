"""Actual HA API, independent observations, private Stores and journal phases.

Synthetic isolated HomeAssistant only. This does not qualify active consumers,
external editor exclusion, YAML transitions or production migration readiness.
"""
from dataclasses import replace
import importlib
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import test_native_input_baseline as fixtures


@unittest.skipUnless(fixtures.HAS_HA, 'native HA dependencies required')
class NativeRegistryReceiptsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.f = fixtures.NativeBaselineTests(
            'test_actual_native_serialization_and_store_full_baseline')
        await self.f.asyncSetUp()
        self.addAsyncCleanup(self.f.asyncTearDown)
        self.modules = {name: importlib.import_module(fixtures.PACKAGE + '.' + name)
                       for name in ('native_registry_receipts', 'native_registry',
                                    'native_registry_transition', 'native_input_observation',
                                    'prepared', 'journal', 'transaction')}

    def _b3_profile(self):
        return importlib.import_module(fixtures.PACKAGE + '.core_profile').__version__ == '2026.12.0b3'

    async def _foreign_device_before_intent(self, kind, *, owned_device=False,
                                            foreign_direction='forward', after_native=False):
        from homeassistant.const import __version__
        if __version__ != '2026.11.1':
            self.skipTest('Core 11.1 only')
        active = kind.startswith('active_')
        kind = kind.removeprefix('active_')
        f, m = self.f, self.modules
        rr, nr, observation, prep, tx = (m[name] for name in (
            'native_registry_receipts', 'native_registry', 'native_input_observation',
            'prepared', 'transaction'))
        foreign = None
        if kind != 'add':
            foreign = f.device.async_get_or_create(config_entry_id=f.entry.entry_id,
                identifiers={('input_boolean', 'unrelated-fixture')}, name='Unrelated')
            await f.device._store.async_save(f.device._data_to_save())
            await f.hass.async_block_till_done()
        f.receipt = fixtures.receipt_for(f.root, f.version)
        captured = await f.capture()
        preparations = prep.native_prepared_store(f.hass)
        await preparations.initialize()
        native_ref = await preparations.create_native_inputs('foreign-inputs', captured)
        io = nr.NativeRegistryIO(f.hass)
        bridge = nr.NativeRegistryBridge(io, None)
        change = await bridge.prepare(
            'device' if owned_device else 'entity',
            f.native_device.id if owned_device else f.row.id,
            {'name_by_user': 'Changed'} if owned_device else {'name': 'Changed'}, f.guard)
        digest = await preparations.create('foreign-change', prep.encode_change(change))
        step = tx.Step('foreign-step', 'registry', change.identity, change.before_revision,
                       change.after_revision, 'foreign-change')
        plan = tx.Plan('foreign-plan', ('registry',), ('registry',), (step,),
                       'scoped-native-registry-only', ('registry',), native_ref)
        store = rr.native_registry_receipt_store(f.hass, preparations)
        await store.initialize()
        operation = 'foreign-device-' + kind
        chain = await rr.RegistryReceiptChain.start(store, operation, plan, f.receipt,
                                                    {'foreign-change': digest})
        async def change_foreign():
            nonlocal foreign
            if kind == 'add':
                foreign = f.device.async_get_or_create(config_entry_id=f.entry.entry_id,
                    identifiers={('input_boolean', 'unrelated-fixture')}, name='Unrelated')
            elif kind == 'update':
                f.device.async_update_device(foreign.id, name='Changed independently')
            else:
                f.device.async_remove_device(foreign.id)
            await f.device._store.async_save(f.device._data_to_save())
            await f.hass.async_block_till_done()
        if not active:
            await change_foreign()
            self.assertTrue(await chain.accept_foreign_device_before_first_intent(f.hass, guard=f.guard))
        foreign_document = io.document('device')
        async def observe(state):
            value = await observation.async_observe_native_inputs(f.hass, f.receipt,
                guard=f.guard, input_state=state)
            return tuple(rr.RegistryRawObservation(row.key, row.raw, row.identity) for row in value.files)
        current = await observe(chain.reconstruct_inputs())
        chain.verify_initial(current)
        fresh_preparations = prep.native_prepared_store(f.hass)
        await fresh_preparations.initialize()
        fresh_store = rr.native_registry_receipt_store(f.hass, fresh_preparations)
        await fresh_store.initialize()
        fresh = rr.RegistryReceiptChain.reopen(fresh_store, operation, plan, f.receipt,
                                              {'foreign-change': digest})
        fresh.verify_initial(current)
        self.assertEqual(fresh.accepted_documents()['core.device_registry']['data'], foreign_document)
        for direction in ('forward', 'rollback'):
            phase = 'intent' if direction == 'forward' else 'undo_intent'
            record = tx.Record(operation, plan, 'applying' if direction == 'forward' else 'rolling_back',
                               (phase,), direction=direction)
            context = tx.PhaseContext(record, 0)
            accepted = chain.reconstruct_inputs()
            before = await observe(accepted)
            intent = await chain.begin(context, before)
            target = change.after if direction == 'forward' else change.before
            if active and direction == foreign_direction and not after_native:
                await change_foreign()
                foreign_document = io.document('device')
            stamp = io.mutate(change, target)
            if active and direction == foreign_direction and after_native:
                await change_foreign()
                foreign_document = io.document('device')
            await io.settle(change)
            await io.flush(change.kind)
            after = await observe(accepted)
            transition = m['native_registry_transition']
            audit = transition.NativeRegistryEffectAudit(change.kind, change.identity,
                'forward' if direction == 'forward' else 'reverse',
                fixtures.digest(before[1 if owned_device else 0].raw),
                fixtures.digest(after[1 if owned_device else 0].raw),
                transition.prepared_registry_digest(change),
                json.loads(stamp.before_json).get('modified_at'),
                json.loads(stamp.after_json).get('modified_at'))
            await chain.complete(intent, context, before, after, mutation=stamp, audit=audit)
            if foreign is not None and (not active or direction == foreign_direction
                                        or foreign_direction == 'forward'):
                device_rows = json.loads(after[1].raw)['data']
                surviving = [row for row in device_rows['devices'] if row['id'] == foreign.id]
                if kind == 'remove':
                    self.assertFalse(surviving)
                    self.assertTrue(any(row['id'] == foreign.id for row in device_rows['deleted_devices']))
                else:
                    self.assertEqual(len(surviving), 1)
                    self.assertEqual(surviving[0]['name'],
                                     'Changed independently' if kind == 'update' else 'Unrelated')
            if owned_device:
                self.assertEqual(io.document('device'), json.loads(after[1].raw)['data'])
                foreign_document = io.document('device')
            else:
                self.assertEqual(io.document('device'), foreign_document)
        fresh_preparations = prep.native_prepared_store(f.hass)
        await fresh_preparations.initialize()
        fresh_store = rr.native_registry_receipt_store(f.hass, fresh_preparations)
        await fresh_store.initialize()
        fresh = rr.RegistryReceiptChain.reopen(fresh_store, operation, plan, f.receipt,
                                              {'foreign-change': digest})
        self.assertEqual(fresh.accepted_documents()['core.device_registry']['data'], foreign_document)
        if owned_device:
            # A new native registry and Store instance read the persisted file;
            # the original live manager and the receipt cache are not consulted.
            from homeassistant.helpers import device_registry as dr
            from homeassistant.helpers.json import _orjson_bytes_default_encoder
            cold = dr.DeviceRegistry(f.hass)
            await cold.async_load()
            self.assertEqual(json.loads(_orjson_bytes_default_encoder(cold._data_to_save())),
                             foreign_document)
            self.assertEqual({row.id for row in f.entity.entities.values()
                              if row.device_id == change.identity}, {f.row.id, f.other.id})

    async def test_native_foreign_device_add_pre_intent(self):
        await self._foreign_device_before_intent('add')

    async def test_native_foreign_device_update_pre_intent(self):
        await self._foreign_device_before_intent('update')

    async def test_restored_placeholder_device_is_not_unrelated(self):
        from homeassistant.const import __version__
        if __version__ != '2026.11.1':
            self.skipTest('Core 11.1 only')
        f, m = self.f, self.modules
        rr, nr, prep, tx = (m[name] for name in (
            'native_registry_receipts', 'native_registry', 'prepared', 'transaction'))
        device = f.device.async_get_or_create(config_entry_id=f.entry.entry_id,
            identifiers={('input_boolean', 'restored-placeholder-device')}, name='Placeholder device')
        row = f.entity.async_update_entity(f.other.entity_id, device_id=device.id)
        row.write_unavailable_state(f.hass)
        state = f.hass.states.get(row.entity_id)
        self.assertEqual(state.state, 'unavailable')
        self.assertIs(state.attributes.get('restored'), True)
        await f.entity._store.async_save(f.entity._data_to_save())
        await f.device._store.async_save(f.device._data_to_save())
        await f.hass.async_block_till_done()
        f.receipt = fixtures.receipt_for(f.root, f.version)
        baseline = await f.capture()
        preparations = prep.native_prepared_store(f.hass)
        await preparations.initialize()
        ref = await preparations.create_native_inputs('placeholder-inputs', baseline)
        bridge = nr.NativeRegistryBridge(nr.NativeRegistryIO(f.hass), None)
        change = await bridge.prepare('entity', f.row.id, {'name': 'Owned name'}, f.guard)
        digest = await preparations.create('placeholder-change', prep.encode_change(change))
        step = tx.Step('placeholder-step', 'registry', change.identity, change.before_revision,
                       change.after_revision, 'placeholder-change')
        plan = tx.Plan('placeholder-plan', ('registry',), ('registry',), (step,),
                       'scoped-native-registry-only', ('registry',), ref)
        store = rr.native_registry_receipt_store(f.hass, preparations)
        await store.initialize()
        chain = await rr.RegistryReceiptChain.start(store, 'placeholder-device-drift', plan,
                                                   f.receipt, {'placeholder-change': digest})
        f.device.async_update_device(device.id, name='Changed independently')
        await f.device._store.async_save(f.device._data_to_save())
        await f.hass.async_block_till_done()
        with self.assertRaisesRegex(rr.RegistryReceiptError, 'foreign_device_scope_invalid'):
            await chain.accept_foreign_device_before_first_intent(f.hass, guard=f.guard)
        self.assertEqual(chain._reconstruct()[2:], (0, {}, None))
        self.assertEqual(f.hass.states.get(row.entity_id).attributes.get('restored'), True)

    async def test_native_foreign_device_remove_pre_intent(self):
        await self._foreign_device_before_intent('remove')

    async def test_native_active_foreign_device_add(self):
        await self._foreign_device_before_intent('active_add')

    async def test_native_active_foreign_device_update(self):
        await self._foreign_device_before_intent('active_update')

    async def test_native_active_foreign_device_remove(self):
        await self._foreign_device_before_intent('active_remove')

    async def test_owned_device_active_foreign_update(self):
        await self._foreign_device_before_intent('active_update', owned_device=True)

    async def test_owned_device_active_foreign_changes_forward_and_reverse(self):
        for kind in ('add', 'update', 'remove'):
            for direction in ('forward', 'rollback'):
                for after_native in (False, True):
                    with self.subTest(kind=kind, direction=direction, after_native=after_native):
                        # Every case gets its own fresh native registry and Stores.
                        await self.asyncSetUp()
                        await self._foreign_device_before_intent('active_' + kind,
                            owned_device=True, foreign_direction=direction, after_native=after_native)

    async def test_native_index_rows_match_storage_and_refuse_drift(self):
        f, nr = self.f, self.modules['native_registry']
        io = nr.NativeRegistryIO(f.hass)
        bridge = nr.NativeRegistryBridge(io, None)
        for kind, identity in (('entity', f.row.id), ('device', f.native_device.id)):
            self.assertEqual(io.row(kind, identity), nr._row(io.document(kind), kind, identity))
            with self.assertRaisesRegex(nr.RegistryConflict, 'identity_missing_or_ambiguous'):
                io.row(kind, 'missing-identity')
        f.entity.async_update_entity(f.row.entity_id, device_id=None)
        before = io.row('entity', f.row.id)
        after = dict(before, entity_id='sensor.renamer_destination_test')
        change = nr.PreparedRegistryChange('entity', f.row.id, json.dumps(before), json.dumps(after))
        bridge._fresh(change, before, lambda: None)
        f.entity.async_get_or_create('sensor', 'test', 'collision-test',
                                     suggested_object_id='renamer_destination_test')
        with self.assertRaisesRegex(nr.RegistryConflict, 'registry_destination_occupied'):
            bridge._fresh(change, before, lambda: None)
        f.entity.async_update_entity(before['entity_id'], name='Changed during await')
        with self.assertRaisesRegex(nr.RegistryConflict, 'registry_revision_changed'):
            bridge._fresh(change, before, lambda: None)
        f.entity.async_remove(before['entity_id'])
        with self.assertRaisesRegex(nr.RegistryConflict, 'identity_missing_or_ambiguous'):
            bridge._fresh(change, before, lambda: None)

    async def _coordinator_checks_both_intents_at_native_boundary(self, active=False, later=False,
                                                                   active_device=False):
        f, m = self.f, self.modules
        rr, nr, observation, prep, journal, tx = (m[name] for name in (
            'native_registry_receipts', 'native_registry', 'native_input_observation',
            'prepared', 'journal', 'transaction'))
        adapter_module = importlib.import_module(fixtures.PACKAGE + '.native_registry_transaction')
        captured = await f.capture()
        preparations = prep.native_prepared_store(f.hass)
        await preparations.initialize()
        baseline_ref = await preparations.create_native_inputs('coordinator-inputs', captured)
        io = nr.NativeRegistryIO(f.hass)
        bridge = nr.NativeRegistryBridge(io, None)
        changes = [await bridge.prepare('entity', f.row.id, {'name': 'Coordinator entity'}, f.guard),
                   await bridge.prepare('device', f.native_device.id,
                                        {'name_by_user': 'Coordinator device'}, f.guard)]
        digests, steps = {}, []
        for index, change in enumerate(changes):
            ref = 'coordinator-' + str(index)
            digests[ref] = await preparations.create(ref, prep.encode_change(change))
            steps.append(tx.Step(ref, 'registry', change.identity, change.before_revision,
                                 change.after_revision, ref))
        plan = tx.Plan('coordinator-plan', ('registry',), ('registry',), tuple(steps),
                       'scoped-native-registry-only', ('registry',), baseline_ref)
        log = journal.native_journal(f.hass)
        await log.initialize()
        store = rr.native_registry_receipt_store(f.hass, preparations)
        await store.initialize()
        operation = 'coordinator-native-operation'
        chain = await rr.RegistryReceiptChain.start(store, operation, plan, f.receipt, digests)
        bridge = nr.NativeRegistryBridge(io, None, native_images=chain.accepted_documents)

        async def observe():
            return await observation.async_observe_native_inputs(f.hass, f.receipt, guard=f.guard)

        async def verify(direction):
            for change in changes:
                if (await bridge.inspect(change)).position != direction:
                    return False
            return True

        adapter = adapter_module.ReceiptedRegistryTransactionAdapter(bridge,
            lambda ref: prep.decode_change(preparations.resolve(ref, digests[ref])),
            chain, observe, log.load, f.guard, full_verify=lambda _: verify('after'),
            full_verify_rollback=lambda _: verify('before'))
        coordinator = tx.Coordinator({'registry': adapter}, log, f.guard,
                                     required_scopes=('registry',))
        original_mutate, calls = io.mutate, []
        effect_errors = []
        original_apply = adapter.apply
        foreign = []
        if self._b3_profile():
            # Profile 2026.12.0b3 (Core 2026.12.0) admits only entity_id moves.
            # These name/name_by_user changes must be refused by the Coordinator
            # preflight before any durable record, intent or native API call.
            registry_before = {kind: Path(f.hass.config.path('.storage', 'core.' + kind + '_registry')).read_bytes()
                               for kind in ('entity', 'device')}
            rows_before = [next(row for row in io.document(change.kind)['entities' if change.kind == 'entity'
                                else 'devices'] if row['id'] == change.identity) for change in changes]
            with patch.object(io, 'mutate', lambda *args: calls.append(args)):
                with self.assertRaisesRegex(tx.Refused, 'registry_profile_scope_unsupported'):
                    await coordinator.apply(plan, plan.fingerprint, operation)
            self.assertEqual(calls, [])
            self.assertIsNone(await log.load(operation))
            self.assertIsNone(chain.active)
            self.assertEqual([next(row for row in io.document(change.kind)['entities' if change.kind == 'entity'
                              else 'devices'] if row['id'] == change.identity) for change in changes], rows_before)
            await f.hass.async_block_till_done()
            self.assertEqual({kind: Path(f.hass.config.path('.storage', 'core.' + kind + '_registry')).read_bytes()
                              for kind in ('entity', 'device')}, registry_before)
            return

        async def diagnosed_apply(step, guard):
            from homeassistant.const import __version__
            if (not active and not foreign and __version__ == '2026.11.1'
                    and (not later or len(calls) == 1)):
                foreign.append(f.device.async_get_or_create(config_entry_id=f.entry.entry_id,
                    identifiers={('input_boolean', 'coordinator-unrelated')}, name='Unrelated'))
                await f.device._store.async_save(f.device._data_to_save())
                await f.hass.async_block_till_done()
            try:
                return await original_apply(step, guard)
            except Exception as err:
                effect_errors.append((type(err).__name__, str(err)))
                raise

        def checked_mutate(change, target):
            # Inspect independently persisted raw journal/sidecar at the exact
            # synchronous native boundary, before calling the real HA API.
            jdata = json.loads(Path(f.hass.config.path('.storage',
                               'ha_entity_renamer.migrations')).read_bytes())['data']
            durable = journal.decode(jdata)[operation]
            index = next(i for i, step in enumerate(plan.steps) if step.identity == change.identity)
            expected = 'intent' if durable.direction == 'forward' else 'undo_intent'
            self.assertEqual(durable.phases[index], expected)
            self.assertEqual(adapter.context.record, durable)
            self.assertIsNotNone(chain.active)
            sdata = json.loads(Path(f.hass.config.path('.storage',
                               'ha_entity_renamer.registry_receipts')).read_bytes())['data']
            self.assertEqual(sdata['events'][chain.active.reference[0]]['payload']['kind'],
                             'registry_intent')
            calls.append((change.identity, durable.direction))
            mutation = original_mutate(change, target)
            if (active and durable.direction == 'forward' and not foreign
                    and (not active_device or change.kind == 'device')):
                foreign.append(f.device.async_get_or_create(config_entry_id=f.entry.entry_id,
                    identifiers={('input_boolean', 'coordinator-active')}, name='Unrelated'))
                # The owned device flush persists both live native rows. An
                # independent concurrent save would correctly trip the write
                # lock fence before the receipt boundary.
                if not active_device:
                    f.hass.async_create_task(f.device._store.async_save(f.device._data_to_save()))
            return mutation

        with patch.object(io, 'mutate', checked_mutate), patch.object(adapter, 'apply', diagnosed_apply):
            applied = await coordinator.apply(plan, plan.fingerprint, operation)
            self.assertEqual(applied.status, 'applied',
                             (applied.reason, applied.phases, calls, effect_errors))
            self.assertEqual(len(calls), 2)
            self.assertEqual(await coordinator.apply(plan, plan.fingerprint, operation), applied)
            self.assertEqual(len(calls), 2)
            restored = await coordinator.rollback(operation)
            self.assertEqual(restored.status, 'rolled_back')
            self.assertEqual(len(calls), 4)
        # Complete persisted chain survives wholly fresh Store and journal views.
        reopened_preparations = prep.native_prepared_store(f.hass)
        await reopened_preparations.initialize()
        reopened_store = rr.native_registry_receipt_store(f.hass, reopened_preparations)
        await reopened_store.initialize()
        reopened_log = journal.native_journal(f.hass)
        await reopened_log.initialize()
        final = await reopened_log.load(operation)
        reopened = rr.RegistryReceiptChain.reopen(reopened_store, operation, final.plan,
                                                 f.receipt, digests)
        observed = await observe()
        if foreign:
            self.assertIsNotNone(f.device.async_get(foreign[0].id))
            self.assertEqual(reopened._reconstruct()[2], 4 if active else 5)
        reopened.expected(tx.PhaseContext(final, 0), tuple(rr.RegistryRawObservation(
            item.key, item.raw, item.identity) for item in observed.files))

    async def test_actual_coordinator_adapter_checks_both_intents_at_native_boundary(self):
        await self._coordinator_checks_both_intents_at_native_boundary()

    async def test_actual_coordinator_active_foreign_device(self):
        from homeassistant.const import __version__
        if __version__ != '2026.11.1':
            self.skipTest('Core 11.1 only')
        await self._coordinator_checks_both_intents_at_native_boundary(active=True)

    async def test_actual_coordinator_active_owned_device_with_foreign_device(self):
        from homeassistant.const import __version__
        if __version__ != '2026.11.1':
            self.skipTest('Core 11.1 only')
        await self._coordinator_checks_both_intents_at_native_boundary(active=True, active_device=True)

    async def test_actual_coordinator_foreign_device_between_owned_effects(self):
        from homeassistant.const import __version__
        if __version__ != '2026.11.1':
            self.skipTest('Core 11.1 only')
        await self._coordinator_checks_both_intents_at_native_boundary(later=True)

    async def test_actual_native_multi_step_chain_reopens_and_reverses(self):
        f, m = self.f, self.modules
        rr, nr, transition, observation, prep, journal, tx = (
            m[name] for name in ('native_registry_receipts', 'native_registry',
                'native_registry_transition', 'native_input_observation', 'prepared',
                'journal', 'transaction'))
        captured = await f.capture()
        preparations = prep.native_prepared_store(f.hass)
        await preparations.initialize()
        baseline_ref = await preparations.create_native_inputs('native-chain-inputs', captured)
        io = nr.NativeRegistryIO(f.hass)
        changes, steps, digests = [], [], {}
        for kind, identity, updates in (
                ('entity', f.row.id, {'name': 'Owned native entity name'}),
                ('device', f.native_device.id, {'name_by_user': 'Owned native device name'})):
            rows = io.document(kind)['entities' if kind == 'entity' else 'devices']
            before = next(row for row in rows if row['id'] == identity)
            change = nr.PreparedRegistryChange(kind, identity, json.dumps(before),
                                               json.dumps(dict(before, **updates)))
            change = replace(change, runtime_before_json=io.capture_runtime(change))
            ref = 'native-chain-' + kind
            digests[ref] = await preparations.create(ref, prep.encode_change(change))
            changes.append(change)
            steps.append(tx.Step(ref, 'registry', identity, change.before_revision,
                                 change.after_revision, ref))
        plan = tx.Plan('native-chain-plan', ('registry',), ('registry',), tuple(steps),
                       'synthetic-native-chain-only', ('registry',), baseline_ref)
        log = journal.native_journal(f.hass)
        await log.initialize()
        operation = 'native-chain-operation'
        record = tx.Record(operation, plan, phases=('pending', 'pending'))
        await log.create(record)
        store = rr.native_registry_receipt_store(f.hass, preparations)
        await store.initialize()
        chain = await rr.RegistryReceiptChain.start(store, operation, plan, f.receipt, digests)

        async def observe(input_state=None):
            result = await observation.async_observe_native_inputs(f.hass, f.receipt,
                guard=f.guard, input_state=input_state)
            self.assertEqual(result.original_receipt_json, captured.receipt_json)
            return tuple(rr.RegistryRawObservation(item.key, item.raw, item.identity)
                         for item in result.files)

        if self._b3_profile():
            # Profile 2026.12.0b3: the same rule as the post-effect validator
            # refuses at RegistryReceiptChain.begin (no durable intent) and at
            # the synchronous native mutation boundary (no registry effect).
            # The first step's intent is refused by begin (a later step would
            # first need a completed predecessor, which b3 never admits).
            record = replace(record, phases=('intent', 'pending'), status='applying')
            await log.save(record)
            ctx = tx.PhaseContext(await log.load(operation), 0)
            before = await observe(chain.reconstruct_inputs())
            with self.assertRaisesRegex(tx.Refused, 'registry_profile_scope_unsupported'):
                await chain.begin(ctx, before)
            self.assertIsNone(chain.active)
            self.assertEqual(await observe(chain.reconstruct_inputs()), before)
            for change in changes:
                before = await observe(chain.reconstruct_inputs())
                rows = io.document(change.kind)['entities' if change.kind == 'entity' else 'devices']
                current = next(row for row in rows if row['id'] == change.identity)
                with self.assertRaisesRegex(tx.Refused, 'registry_profile_scope_unsupported'):
                    io.mutate(change, change.after)
                await f.hass.async_block_till_done()
                self.assertEqual(next(row for row in io.document(change.kind)['entities' if change.kind == 'entity'
                                      else 'devices'] if row['id'] == change.identity), current)
                self.assertEqual(await observe(chain.reconstruct_inputs()), before)
            # An entity_id-only move on an ordinary entity stays admitted.
            rows = io.document('entity')['entities']
            plain = next(row for row in rows if row['id'] == f.row.id)
            moved = nr.PreparedRegistryChange('entity', f.row.id, json.dumps(plain),
                json.dumps(dict(plain, entity_id=plain['entity_id'] + '_b3_moved')))
            transition.assert_profile_registry_scope(moved, version='2026.12.0b3')
            return
        for direction, indices in (('forward', range(2)), ('rollback', reversed(range(2)))):
            for index in indices:
                phases = list(record.phases)
                phases[index] = 'intent' if direction == 'forward' else 'undo_intent'
                record = replace(record, phases=tuple(phases), direction=direction,
                    status='applying' if direction == 'forward' else 'rolling_back')
                await log.save(record)
                ctx = tx.PhaseContext(await log.load(operation), index)
                accepted_before = chain.reconstruct_inputs()
                before = await observe(accepted_before)
                intent = await chain.begin(ctx, before)
                f.guard()
                change = changes[index]
                stamp = io.mutate(change, change.after if direction == 'forward' else change.before)
                await io.settle()
                await io.flush(change.kind)
                f.guard()
                # The pending effect may update native raw/identity only. The
                # original non-native graph stays exact in this observation.
                after = await observe(accepted_before)
                key = 'core.' + change.kind + '_registry'
                source = next(item.raw for item in before if item.key == key)
                result = next(item.raw for item in after if item.key == key)
                audit = transition.NativeRegistryEffectAudit(change.kind, change.identity,
                    'forward' if direction == 'forward' else 'reverse',
                    fixtures.digest(source), fixtures.digest(result),
                    transition.prepared_registry_digest(change),
                    json.loads(stamp.before_json).get('modified_at'),
                    json.loads(stamp.after_json).get('modified_at'))
                await chain.complete(intent, ctx, before, after, mutation=stamp, audit=audit)
                f.guard()
                accepted_after = chain.reconstruct_inputs()
                accepted_after.assert_current(f.receipt)
                self.assertEqual(await observe(accepted_after), after)
                phases[index] = 'verified' if direction == 'forward' else 'undone'
                record = replace(record, phases=tuple(phases))
                await log.save(record)
                fresh_preparations = prep.native_prepared_store(f.hass)
                await fresh_preparations.initialize()
                fresh_store = rr.native_registry_receipt_store(f.hass, fresh_preparations)
                await fresh_store.initialize()
                fresh_log = journal.native_journal(f.hass)
                await fresh_log.initialize()
                recovered = await fresh_log.load(operation)
                reopened = rr.RegistryReceiptChain.reopen(fresh_store, operation,
                                                         recovered.plan, f.receipt, digests)
                stable = tx.PhaseContext(recovered, index)
                self.assertEqual(reopened.expected(stable, after), chain.expected(stable, after))
                self.assertFalse(reopened.writable)
                # Original receipt never becomes fresh authorization after native changes.
                with self.assertRaises(ValueError):
                    fixtures.validation.assert_validation_current(f.receipt)
        for change in changes:
            rows = io.document(change.kind)['entities' if change.kind == 'entity' else 'devices']
            restored = next(row for row in rows if row['id'] == change.identity)
            self.assertEqual({k: v for k, v in restored.items() if k != 'modified_at'},
                             {k: v for k, v in change.before.items() if k != 'modified_at'})
        self.assertLess(Path(f.hass.config.path('.storage',
                        'ha_entity_renamer.registry_receipts')).stat().st_size, 50000)


if __name__ == '__main__':
    unittest.main()
