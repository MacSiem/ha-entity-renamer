"""Synthetic durable chain cases. Owner runs via FIFO on integrated candidate.

No HA/native/private inputs are read. These tests cannot establish caller read
provenance, shared locks, native observer coverage or migration readiness.
"""
from core_versions import CORE_12
from copy import deepcopy
from dataclasses import replace
import hashlib
import importlib
import json
import os
from pathlib import Path
import stat
import sys
from types import ModuleType
import unittest

COMPONENT = Path(os.environ.get('RENAMER_COMPONENT_DIR',
                 str(Path(__file__).resolve().parents[1] / 'custom_components/ha_entity_renamer')))
PACKAGE = '_registry_receipts_regression'
package = ModuleType(PACKAGE)
package.__path__ = [str(COMPONENT)]
sys.modules[PACKAGE] = package
receipts = importlib.import_module(PACKAGE + '.native_registry_receipts')
native = importlib.import_module(PACKAGE + '.native_registry')
transition = importlib.import_module(PACKAGE + '.native_registry_transition')
prepared = importlib.import_module(PACKAGE + '.prepared')
baseline = importlib.import_module(PACKAGE + '.native_input_baseline')
validation = importlib.import_module(PACKAGE + '.yaml_validation')
tx = importlib.import_module(PACKAGE + '.transaction')


def raw(document):
    return json.dumps(document, ensure_ascii=True, indent=1).encode() + b'\n'


def sha(data):
    return hashlib.sha256(data).hexdigest()


class MemoryDurable:
    """Independent durable image; fail-after-save models lost acknowledgement."""
    def __init__(self):
        self.value = None
        self.lose_ack = False
        self.saves = 0

    async def load(self):
        return deepcopy(self.value), self.value is not None

    async def save(self, value):
        self.value = deepcopy(value)
        self.saves += 1
        if self.lose_ack:
            self.lose_ack = False
            raise OSError('synthetic lost save acknowledgement')


async def fixture(padding=0, deleted_count=0, version='2026.10.2', device_collision_token=False):
    data = [
        {'entities': [{'id': 'one', 'entity_id': 'sensor.one', 'name': 'One',
                       'modified_at': 'original', 'opaque': {'keep': [False, 1.0]}},
                      {'id': 'two', 'entity_id': 'sensor.two', 'name': 'Two',
                       'modified_at': 'original'},
                      {'id': 'foreign', 'entity_id': 'sensor.foreign', 'name': None,
                       'modified_at': 'never-change'}],
         'deleted_entities': [{'id': 'deleted', 'foreign': True}], 'settings': {}},
        {'devices': [{'id': 'device', 'name_by_user': 'Device', 'modified_at': 'original'},
                     {'id': 'other-device', 'name_by_user': None}],
         'deleted_devices': [], 'child_devices': []},
        {'entries': [{'entry_id': 'entry', 'options': {'foreign': True},
                      'subentries': [{'subentry_id': 'nested', 'data': {'keep': 1}}]}]},
    ]
    if deleted_count:
        data[0]['deleted_entities'] = [dict(id=f'deleted-{i:024d}',
            **{f'field_{field:02d}': 'x' * 9 for field in range(28)})
            for i in range(deleted_count)]
    data[0]['entities'][2]['padding'] = 'x' * padding
    data[1]['devices'][1]['padding'] = 'x' * padding
    data[2]['entries'][0]['padding'] = 'x' * padding
    if version in ('2026.11.1', '2026.11.3') + CORE_12 and not padding:
        del data[1]['devices'][1]['padding']
        data[1]['devices'][1].update(area_id=None, config_entry_id='entry',
            config_subentry_id=None, connections=[], created_at='created', disabled_by=None,
            disabled_by_undefined=False, identifiers=[], labels=[])
        data[2]['entries'][0]['domain'] = 'input_boolean'
    if device_collision_token:
        data[1]['devices'][0]['identifiers'] = [['input_boolean', 'selected-token']]
    schemas = [(1, 24 if version in ('2026.11.1', '2026.11.3') + CORE_12 else 23), (3, 4), (1, 5)]
    observations = tuple(receipts.RegistryRawObservation(key, raw({
        'key': key, 'version': schemas[i][0], 'minor_version': schemas[i][1],
        'data': data[i]}),
        (7, i + 100, stat.S_IFREG | 0o600)) for i, key in enumerate(receipts.KEYS))
    sources = tuple(sorted(('.storage/' + o.key, sha(o.raw), *o.identity[:2]) for o in observations))
    directories = (
        ('.', (('.storage', stat.S_IFDIR | 0o700, 7, 50),), None),
        ('.storage', tuple(sorted((o.key, o.identity[2], *o.identity[:2]) for o in observations)),
         tuple(sorted(receipts.KEYS))),
    )
    receipt = validation.ValidationReceipt('/synthetic/never-read', sources, directories,
                                           (), ('script',), (), version)
    files = tuple(baseline.NativeInputFile(o.key, o.raw, o.identity,
                  baseline._json(json.loads(o.raw)['data'])) for o in observations)
    original = baseline.NativeInputBaseline(baseline._receipt_bytes(receipt), files)
    prep_disk, sidecar_disk = MemoryDurable(), MemoryDurable()
    preparations = prepared.PreparedStore(prep_disk)
    await preparations.initialize()
    native_ref = await preparations.create_native_inputs('original-inputs', original)
    changes = []
    for kind, index, updates in (('entity', 0, {'entity_id': 'sensor.renamed'}),
                                 ('entity', 1, {'name': 'New name'}),
                                 ('device', 0, {'name_by_user': 'New device'})):
        source = deepcopy(data[0 if kind == 'entity' else 1]['entities' if kind == 'entity' else 'devices'][index])
        changes.append(native.PreparedRegistryChange(kind, source['id'],
                       json.dumps(source), json.dumps(dict(source, **updates))))
    digests, steps = {}, []
    for i, change in enumerate(changes):
        ref = 'change-' + str(i)
        digests[ref] = await preparations.create(ref, prepared.encode_change(change))
        steps.append(tx.Step('step-' + str(i), 'registry', change.identity,
                            change.before_revision, change.after_revision, ref))
    plan = tx.Plan('original-plan', ('registry',), ('registry',), tuple(steps),
                   'synthetic-coverage-only', ('registry',), native_ref)
    store = receipts.RegistryReceiptStore(sidecar_disk, preparations)
    await store.initialize()
    chain = await receipts.RegistryReceiptChain.start(store, 'provided-operation-id',
                                                     plan, receipt, digests)
    return {'chain': chain, 'store': store, 'preparations': preparations,
            'prep_disk': prep_disk, 'sidecar_disk': sidecar_disk, 'plan': plan,
            'receipt': receipt, 'digests': digests, 'observations': observations,
            'changes': changes}


def context(f, index, phases, direction='forward'):
    record = tx.Record('provided-operation-id', f['plan'],
                       'applying' if direction == 'forward' else 'rolling_back',
                       tuple(phases), direction=direction)
    return tx.PhaseContext(record, index)


def effect(observations, change, direction='forward', stamp='native-returned-stamp'):
    result = list(observations)
    key = 'core.' + change.kind + '_registry'
    i = receipts.KEYS.index(key)
    document = json.loads(observations[i].raw)
    plural = 'entities' if change.kind == 'entity' else 'devices'
    rows = document['data'][plural]
    index = next(n for n, row in enumerate(rows) if row['id'] == change.identity)
    before = deepcopy(rows[index])
    origin = change.before if direction == 'forward' else change.after
    destination = change.after if direction == 'forward' else change.before
    for field in origin:
        if origin[field] != destination[field]:
            rows[index][field] = destination[field]
    rows[index]['modified_at'] = stamp
    after = deepcopy(rows[index])
    if change.kind == 'entity' and before['entity_id'] != after['entity_id']:
        rows.append(rows.pop(index))
    previous = observations[i]
    result[i] = receipts.RegistryRawObservation(key, raw(document),
                 (previous.identity[0], previous.identity[1] + 10, previous.identity[2]))
    mutation = native.NativeRegistryMutation(change.kind, change.identity,
                                             json.dumps(before), json.dumps(after))
    audit = transition.NativeRegistryEffectAudit(change.kind, change.identity,
        'forward' if direction == 'forward' else 'reverse', sha(previous.raw), sha(result[i].raw),
        transition.prepared_registry_digest(change), before['modified_at'], after['modified_at'])
    return tuple(result), mutation, audit


async def reopened(f):
    preparations = prepared.PreparedStore(f['prep_disk'])
    await preparations.initialize()
    store = receipts.RegistryReceiptStore(f['sidecar_disk'], preparations)
    await store.initialize()
    return receipts.RegistryReceiptChain.reopen(store, 'provided-operation-id',
              f['plan'], f['receipt'], f['digests'])


class RegistryReceiptTests(unittest.IsolatedAsyncioTestCase):
    async def test_cached_events_require_exact_unchanged_authenticated_tree(self):
        from unittest.mock import patch
        f = await fixture()
        chain, store = f['chain'], f['chain'].store
        key = 'rr-' + 'a' * 64
        await store.create(key, {'unrelated': {'sample': [-0.0, True, 1]}})
        chain._reconstruct()  # Authenticate the new generation first.
        with patch.object(chain, '_cache_key', side_effect=AssertionError('unneeded digest')):
            chain._reconstruct()  # Full exact comparison, no rehash on a hit.

        original = deepcopy(store.rows[key])
        for value in (0.0, False, 1.0):
            store.rows[key] = deepcopy(original)
            if type(value) is float and value == 0:
                store.rows[key]['payload']['unrelated']['sample'][0] = value
            elif type(value) is bool:
                store.rows[key]['payload']['unrelated']['sample'][1] = value
            else:
                store.rows[key]['payload']['unrelated']['sample'][2] = value
            with self.assertRaisesRegex(receipts.RegistryReceiptError, 'event_digest_mismatch'):
                chain._reconstruct()
        store.rows[key] = original
        chain._reconstruct()
        # Reordering the event store must not use the old generation shortcut.
        store.rows = dict(reversed(list(store.rows.items())))
        with patch.object(chain, '_cache_key', wraps=chain._cache_key) as digest:
            chain._reconstruct()
            self.assertGreater(digest.call_count, 0)
        # Newly inserted malformed events remain rejected, never hidden by cache.
        store.rows['rr-' + 'b' * 64] = {'digest': '0' * 64, 'payload': {'foreign': True}}
        with self.assertRaisesRegex(receipts.RegistryReceiptError, 'event_digest_mismatch'):
            chain._reconstruct()

    async def test_large_event_tree_uses_original_digest_validation(self):
        from unittest.mock import patch
        f = await fixture()
        chain, store = f['chain'], f['chain'].store
        with patch.object(receipts, '_MAX_CACHED_EVENT_NODES', 1):
            chain._cache = None
            chain._reconstruct()
            self.assertIsNone(chain._cache_rows_check)
            with patch.object(chain, '_cache_key', wraps=chain._cache_key) as digest:
                chain._reconstruct()
                self.assertGreater(digest.call_count, 0)
            store.rows[chain.root_id]['payload']['schema'] = -0.0
            with self.assertRaises(receipts.RegistryReceiptError):
                chain._reconstruct()

    async def test_input_comparison_preserves_evidence_without_detached_copies(self):
        from unittest.mock import patch
        f = await fixture(padding=25)
        chain = f['chain']
        state = chain.reconstruct_inputs()
        with patch.object(receipts.AcceptedInputState, '__init__', side_effect=AssertionError('no comparison copy')), \
             patch.object(receipts.AcceptedInputState, 'documents', side_effect=AssertionError('no getter copy')), \
             patch.object(chain, 'accepted_documents', side_effect=AssertionError('no chain copy')):
            self.assertTrue(chain.matches_input_state(state))
            self.assertTrue(chain.matches_input_state(state, documents_only=True))
        state._documents['core.entity_registry']['data']['entities'][0]['opaque']['keep'].append('drift')
        self.assertFalse(chain.matches_input_state(state))
        self.assertFalse(chain.matches_input_state(state, documents_only=True))

    async def test_large_state_inputs_guard_heartbeat(self):
        import asyncio
        from time import monotonic
        from homeassistant import block_async_io
        from unittest.mock import patch
        binding = importlib.import_module(PACKAGE + '.native_template_state_binding')
        f = await fixture(deleted_count=37_275)
        self.assertGreater(len(f['observations'][0].raw), 24_000_000)
        self.assertLess(len(f['observations'][0].raw), 32 * 1024 * 1024)
        chain = f['chain']
        state = chain.reconstruct_inputs()
        times = []
        running = True
        async def heartbeat():
            while running:
                times.append(monotonic())
                await asyncio.sleep(0.05)
        ticker = asyncio.create_task(heartbeat())
        await asyncio.sleep(0)
        self.assertFalse(block_async_io._BLOCKED_CALLS.calls)
        try:
            with patch.object(block_async_io, '_IN_TESTS', False):
                block_async_io.enable()
            for _ in range(4):
                self.assertIs(binding._state_inputs(chain, state), state)
                await asyncio.sleep(0.06)
        finally:
            running = False
            await ticker
            for row in block_async_io._BLOCKED_CALLS.calls:
                setattr(row.object, row.function, row.original_func)
            block_async_io._BLOCKED_CALLS.calls.clear()
        gap = max(b - a for a, b in zip(times, times[1:]))
        print(f'large_guard_bytes={len(f["observations"][0].raw)} rows=37275 heartbeat_max_seconds={gap:.3f}')
        self.assertLess(gap, 2.0)

    async def test_state_inputs_guard_compares_without_copy_and_rejects_drift(self):
        from unittest.mock import patch
        binding = importlib.import_module(PACKAGE + '.native_template_state_binding')
        f = await fixture(padding=25)
        chain = f['chain']
        state = chain.reconstruct_inputs()
        with patch.object(receipts.AcceptedInputState, '__init__', side_effect=AssertionError('copy')), \
             patch.object(receipts.AcceptedInputState, 'documents', side_effect=AssertionError('copy')), \
             patch.object(chain, 'accepted_documents', side_effect=AssertionError('copy')):
            self.assertIs(binding._state_inputs(chain, state), state)
        _, documents = binding._state_inputs(chain, state, _with_documents=True)
        documents['core.entity_registry']['data']['entities'].clear()
        self.assertIs(binding._state_inputs(chain, state), state)
        for field in ('head', 'source', 'documents'):
            changed = chain.reconstruct_inputs()
            if field == 'head':
                changed.head = '0' * 64
            elif field == 'source':
                changed._sources['.storage/core.entity_registry'][0] = '0' * 64
            else:
                changed._documents['core.entity_registry']['data']['entities'].clear()
            with self.subTest(field=field), self.assertRaises(Exception):
                binding._state_inputs(chain, changed)
        chain.store.rows[chain.root_id]['payload']['schema'] = -1
        with self.assertRaises(receipts.RegistryReceiptError):
            binding._state_inputs(chain, state)

    async def test_state_inputs_pending_intent_keeps_existing_fences(self):
        from unittest.mock import patch
        binding = importlib.import_module(PACKAGE + '.native_template_state_binding')
        f = await fixture()
        chain = f['chain']
        state = chain.reconstruct_inputs()
        await chain.begin(context(f, 0, ['intent', 'pending', 'pending']), f['observations'])
        with patch.object(state, 'assert_current') as physical:
            self.assertIs(binding._state_inputs(chain, state), state)
            physical.assert_called_once()
        original_read = chain.store.read
        def foreign_intent(key):
            row = original_read(key)
            if key == chain.active.reference[0]:
                row['payload']['kind'] = 'yaml_intent'
            return row
        with patch.object(chain.store, 'read', side_effect=foreign_intent):
            with self.assertRaises(Exception):
                binding._state_inputs(chain, state)
        chain.active = None
        with self.assertRaises(receipts.RegistryReceiptError):
            binding._state_inputs(chain, state)

    async def test_state_inputs_expired_live_hook_refuses(self):
        from unittest.mock import patch
        binding = importlib.import_module(PACKAGE + '.native_template_state_binding')
        f = await fixture()
        chain = f['chain']
        state = chain.reconstruct_inputs()
        def expired():
            raise ValueError('expired live input')
        state._live_check = expired
        with patch.object(chain, 'live_yaml_inputs', return_value=state):
            with self.assertRaisesRegex(ValueError, 'expired live input'):
                binding._state_inputs(chain, state, live_intent=object(), live_context=object())

    async def test_input_comparison_rejects_head_source_and_original_drift(self):
        f = await fixture()
        chain = f['chain']
        for field in ('head', 'source', 'original'):
            state = chain.reconstruct_inputs()
            if field == 'head':
                state.head = '0' * 64
            elif field == 'source':
                state._sources['.storage/core.entity_registry'][0] = '0' * 64
            else:
                state.original_json = '{}'
            self.assertFalse(chain.matches_input_state(state), field)
        state = chain.reconstruct_inputs()
        documents = state.documents()
        documents['core.entity_registry']['data']['entities'].clear()
        self.assertTrue(chain.matches_input_state(state))
        self.assertFalse(chain.matches_input_state(object()))
        state._live_check = lambda: None
        self.assertFalse(chain.matches_input_state(state))
        self.assertTrue(chain.matches_input_state(state, documents_only=True))

    async def test_reconstructed_inputs_detach_all_cached_native_documents(self):
        f = await fixture()
        chain = f['chain']
        state = chain.reconstruct_inputs()
        expected = state.documents()
        cached, *_ = chain._reconstruct()
        # Mutate the actual reconstruction source after state construction. A
        # shallow constructor copy would expose these nested changes to state.
        cached['core.entity_registry']['document']['data']['entities'][0][
            'opaque']['keep'].append('changed')
        cached['core.device_registry']['document']['data']['devices'][0][
            'name_by_user'] = 'changed'
        cached['core.config_entries']['document']['data']['entries'][0][
            'subentries'][0]['data']['keep'] = 99
        self.assertNotEqual({key: value['document'] for key, value in cached.items()},
                            expected)
        self.assertEqual(state.documents(), expected)

    async def test_reconstructed_input_accessors_cannot_mutate_accepted_evidence(self):
        f = await fixture()
        state = f['chain'].reconstruct_inputs()
        peer = f['chain'].reconstruct_inputs()
        documents, sources = state.documents(), state.sources()
        documents['core.entity_registry']['data']['entities'][0]['opaque'][
            'keep'].append('changed')
        del documents['core.config_entries']
        sources['.storage/core.entity_registry'][0] = '0' * 64
        self.assertNotEqual(state.documents(), documents)
        self.assertNotEqual(state.sources(), sources)
        self.assertTrue(state.same_evidence(peer))

    async def test_reconstructed_input_equality_rejects_nested_evidence_drift(self):
        f = await fixture()
        state = f['chain'].reconstruct_inputs()
        documents = state.documents()
        documents['core.entity_registry']['data']['entities'][0]['opaque'][
            'keep'].append('changed')
        changed_documents = receipts.AcceptedInputState(state.original_json,
            state.head, state.sources(), documents)
        self.assertFalse(state.same_evidence(changed_documents))
        sources = state.sources()
        sources['.storage/core.entity_registry'][0] = '0' * 64
        changed_sources = receipts.AcceptedInputState(state.original_json,
            state.head, sources, state.documents())
        self.assertFalse(state.same_evidence(changed_sources))

    async def test_multiple_registry_forward_reopen_reverse(self):
        f = await fixture()
        phases, observations = ['pending'] * 3, f['observations']
        for direction, indices in (('forward', range(3)), ('rollback', reversed(range(3)))):
            for i in indices:
                phases[i] = 'intent' if direction == 'forward' else 'undo_intent'
                ctx = context(f, i, phases, direction)
                intent = await f['chain'].begin(ctx, observations)
                result, mutation, audit = effect(observations, f['changes'][i], direction,
                                                  direction + str(i))
                await f['chain'].complete(intent, ctx, observations, result,
                                          mutation=mutation, audit=audit)
                phases[i] = 'verified' if direction == 'forward' else 'undone'
                stable = context(f, i, phases, direction)
                current = await reopened(f)
                self.assertEqual(current.expected(stable, result),
                                 f['chain'].expected(stable, result))
                self.assertEqual(current.plan.fingerprint, f['plan'].fingerprint)
                observations = result
        final = json.loads(observations[0].raw)
        self.assertEqual([r['id'] for r in final['data']['entities']], ['two', 'foreign', 'one'])
        self.assertEqual(next(r for r in final['data']['entities'] if r['id'] == 'one')['entity_id'], 'sensor.one')
        self.assertNotEqual(sha(observations[0].raw), sha(f['observations'][0].raw))

    async def test_before_requires_exact_raw_and_entire_expected_image_identity(self):
        for variation in ('format', 'foreign', 'inode', 'mode', 'dev', 'bool', 'order'):
            with self.subTest(variation=variation):
                f = await fixture()
                observations = list(f['observations'])
                original = observations[0]
                if variation == 'format':
                    observations[0] = replace(original, raw=json.dumps(json.loads(original.raw)).encode())
                elif variation == 'foreign':
                    doc = json.loads(original.raw)
                    doc['data']['entities'][2]['name'] = 'foreign edit'
                    observations[0] = replace(original, raw=raw(doc))
                elif variation == 'order':
                    observations.reverse()
                else:
                    identity = list(original.identity)
                    at = {'inode': 1, 'mode': 2, 'dev': 0, 'bool': 0}[variation]
                    identity[at] = True if variation == 'bool' else identity[at] + 1
                    observations[0] = replace(original, identity=tuple(identity))
                with self.assertRaises(ValueError):
                    await f['chain'].begin(context(f, 0, ['intent', 'pending', 'pending']), tuple(observations))
                self.assertEqual(len(f['store'].rows), 1)

    async def test_operation_plan_phase_and_preparation_bindings(self):
        f = await fixture()
        ctx = context(f, 0, ['intent', 'pending', 'pending'])
        bad_contexts = [replace(ctx, record=replace(ctx.record, operation_id='other')),
                        replace(ctx, record=replace(ctx.record, plan=replace(f['plan'], plan_id='other'))),
                        replace(ctx, record=replace(ctx.record, phases=('pending',) * 3)),
                        replace(ctx, record=replace(ctx.record, direction='rollback')),
                        replace(ctx, record=replace(ctx.record, status='unknown')),
                        context(f, 1, ['pending', 'intent', 'pending'])]
        for bad in bad_contexts:
            with self.subTest(context=bad):
                with self.assertRaises(Exception):
                    await f['chain'].begin(bad, f['observations'])
        with self.assertRaises(ValueError):
            receipts.RegistryReceiptChain.reopen(f['store'], 'provided-operation-id', f['plan'],
                f['receipt'], {**f['digests'], 'change-0': '0' * 64})

    async def test_result_delta_stamp_and_audit_all_required(self):
        for variation in ('foreign', 'audit', 'mutation', 'identity', 'other-file', 'intent', 'context'):
            with self.subTest(variation=variation):
                f = await fixture()
                ctx = context(f, 0, ['intent', 'pending', 'pending'])
                intent = await f['chain'].begin(ctx, f['observations'])
                result, mutation, audit = effect(f['observations'], f['changes'][0])
                if variation == 'foreign':
                    result = list(result)
                    doc = json.loads(result[0].raw)
                    doc['data']['entities'][0]['name'] = 'foreign beside real rename'
                    result[0] = replace(result[0], raw=raw(doc))
                    audit = replace(audit, result_sha256=sha(result[0].raw))
                    result = tuple(result)
                elif variation == 'audit':
                    audit = replace(audit, modified_at_after='fabricated result-only audit')
                elif variation == 'mutation':
                    mutation = replace(mutation, before_json=mutation.after_json)
                elif variation == 'identity':
                    result = (replace(result[0], identity=(8, 900, stat.S_IFREG | 0o600)), *result[1:])
                elif variation == 'other-file':
                    doc = json.loads(result[2].raw)
                    doc['data']['entries'][0]['options']['foreign'] = False
                    result = (*result[:2], replace(result[2], raw=raw(doc)))
                elif variation == 'intent':
                    intent = receipts.RegistryIntent(intent.reference)
                else:
                    ctx = replace(ctx, index=1)
                with self.assertRaises(Exception):
                    await f['chain'].complete(intent, ctx, f['observations'], result,
                                              mutation=mutation, audit=audit)
                self.assertEqual(len(f['store'].rows), 2)

    async def test_unresolved_intent_stays_unknown_no_replay_or_result_only_recovery(self):
        f = await fixture()
        ctx = context(f, 0, ['intent', 'pending', 'pending'])
        intent = await f['chain'].begin(ctx, f['observations'])
        with self.assertRaisesRegex(ValueError, 'unresolved_intent'):
            await f['chain'].begin(ctx, f['observations'])
        current = await reopened(f)
        with self.assertRaisesRegex(ValueError, 'unresolved_intent'):
            current.expected(ctx, f['observations'])
        with self.assertRaisesRegex(ValueError, 'read_only'):
            await current.begin(ctx, f['observations'])
        result, mutation, audit = effect(f['observations'], f['changes'][0])
        with self.assertRaisesRegex(ValueError, 'intent_not_live'):
            await current.complete(intent, ctx, f['observations'], result, mutation=mutation, audit=audit)
        with self.assertRaisesRegex(ValueError, 'mutation_invalid'):
            await f['chain'].complete(intent, ctx, f['observations'], result, mutation=None, audit=audit)
        with self.assertRaisesRegex(ValueError, 'event_exists_no_replay'):
            await receipts.RegistryReceiptChain.start(f['store'], 'provided-operation-id',
                       f['plan'], f['receipt'], f['digests'])

    async def test_foreign_device_drift_remains_closed_at_durable_boundaries(self):
        """Older schemas and in-flight device deltas remain fail closed.

        Exercise independent add/update/remove before intent and between intent
        and readback, including a device mutation in the same registry. Reopen
        must keep the latter outcome unresolved rather than infer success.
        """
        def drift(observations, kind):
            items = list(observations)
            original = items[1]
            document = json.loads(original.raw)
            devices = document['data']['devices']
            if kind == 'add':
                devices.append({'id': 'new-foreign-device', 'name_by_user': 'New'})
            elif kind == 'update':
                devices[1]['name_by_user'] = 'Changed independently'
            else:
                devices.pop(1)
            items[1] = replace(original, raw=raw(document),
                identity=(original.identity[0], original.identity[1] + 20, original.identity[2]))
            return tuple(items)

        for kind in ('add', 'update', 'remove'):
            with self.subTest(kind=kind, boundary='before_intent'):
                f = await fixture()
                ctx = context(f, 0, ['intent', 'pending', 'pending'])
                with self.assertRaisesRegex(receipts.RegistryReceiptError, 'source_observation_mismatch'):
                    await f['chain'].begin(ctx, drift(f['observations'], kind))
                self.assertEqual(len(f['store'].rows), 1)
                fresh = await reopened(f)
                with self.assertRaisesRegex(receipts.RegistryReceiptError, 'source_observation_mismatch'):
                    fresh.verify_initial(drift(f['observations'], kind))

            for index in (0, 2):
                with self.subTest(kind=kind, boundary='after_intent', registry=index):
                    f = await fixture()
                    # Reach the device step through both authenticated predecessors.
                    observations = f['observations']
                    for previous in range(index):
                        phases = ['verified' if i < previous else 'intent' if i == previous
                                  else 'pending' for i in range(3)]
                        ctx = context(f, previous, phases)
                        intent = await f['chain'].begin(ctx, observations)
                        result, mutation, audit = effect(observations, f['changes'][previous])
                        await f['chain'].complete(intent, ctx, observations, result,
                                                  mutation=mutation, audit=audit)
                        observations = result
                    phases = ['verified' if i < index else 'intent' if i == index
                              else 'pending' for i in range(3)]
                    ctx = context(f, index, phases)
                    intent = await f['chain'].begin(ctx, observations)
                    result, mutation, audit = effect(observations, f['changes'][index])
                    result = drift(result, kind)
                    if index == 2:
                        audit = replace(audit, result_sha256=sha(result[1].raw))
                    count = len(f['store'].rows)
                    with self.assertRaises((receipts.RegistryReceiptError,
                                            transition.RegistryTransitionError)):
                        await f['chain'].complete(intent, ctx, observations, result,
                                                  mutation=mutation, audit=audit)
                    self.assertEqual(len(f['store'].rows), count)
                    fresh = await reopened(f)
                    with self.assertRaisesRegex(receipts.RegistryReceiptError, 'unknown_unresolved_intent'):
                        fresh.expected(ctx, result)

    async def test_pre_intent_foreign_device_event_replays_and_keeps_effect_fenced(self):
        from unittest.mock import patch
        observation_module = importlib.import_module(PACKAGE + '.native_input_observation')
        for kind in ('add', 'update', 'remove', 'selected', 'unknown', 'member'):
            with self.subTest(kind=kind):
                f = await fixture(version='2026.11.1')
                items = list(f['observations'])
                document = json.loads(items[1].raw)
                devices = document['data']['devices']
                if kind == 'add':
                    devices.append({'id': 'new-foreign-device', 'name_by_user': 'New'})
                elif kind == 'remove':
                    removed = devices.pop(1)
                    keys = ('area_id', 'config_entry_id', 'config_subentry_id', 'connections',
                            'created_at', 'disabled_by', 'disabled_by_undefined', 'identifiers',
                            'id', 'labels', 'name_by_user')
                    document['data']['deleted_devices'].append(dict(
                        {key: removed[key] for key in keys}, modified_at='removed',
                        orphaned_timestamp=None, domain='input_boolean'))
                elif kind == 'selected':
                    devices[0]['name_by_user'] = 'Changed'
                elif kind == 'unknown':
                    devices[1]['unrecognized_field'] = 'Changed'
                elif kind == 'member':
                    devices[1]['via_device_id'] = 'device'
                else:
                    devices[1]['name_by_user'] = 'Changed'
                items[1] = replace(items[1], raw=raw(document),
                    identity=(items[1].identity[0], items[1].identity[1] + 20, items[1].identity[2]))
                items = tuple(items)
                observed = observation_module.NativeInputObservation(f['chain'].baseline.receipt_json,
                    '2026.11.1', tuple(baseline.NativeInputFile(item.key, item.raw, item.identity,
                        baseline._json(json.loads(item.raw)['data'])) for item in items))
                async def observe(*args, **kwargs):
                    return observed
                with patch.object(observation_module, 'async_observe_native_inputs', observe):
                    if kind in ('selected', 'unknown', 'member'):
                        with self.assertRaisesRegex(receipts.RegistryReceiptError, 'foreign_device_scope_invalid'):
                            await f['chain'].accept_foreign_device_before_first_intent(object(), guard=lambda: None)
                        self.assertEqual(len(f['store'].rows), 1)
                        continue
                    self.assertTrue(await f['chain'].accept_foreign_device_before_first_intent(
                        object(), guard=lambda: None))
                current = await reopened(f)
                current.verify_initial(items)
                self.assertEqual(current.accepted_documents()['core.device_registry'], document)
                self.assertEqual(current.accepted_documents()['core.device_registry']['data']['devices'][0],
                                 json.loads(f['observations'][1].raw)['data']['devices'][0])
                ctx = context(f, 0, ['intent', 'pending', 'pending'])
                intent = await f['chain'].begin(ctx, items)
                result, mutation, audit = effect(items, f['changes'][0])
                await f['chain'].complete(intent, ctx, items, result, mutation=mutation, audit=audit)
                fresh = await reopened(f)
                stable = context(f, 0, ['verified', 'pending', 'pending'])
                fresh.expected(stable, result)
                self.assertEqual(fresh.accepted_documents()['core.device_registry'], document)

    async def test_active_entity_effect_with_foreign_device_add_replays(self):
        f = await fixture(version='2026.11.1')
        ctx = context(f, 0, ['intent', 'pending', 'pending'])
        before = f['observations']
        intent = await f['chain'].begin(ctx, before)
        changed, mutation, audit = effect(before, f['changes'][0])
        items = list(changed)
        document = json.loads(items[1].raw)
        document['data']['devices'].append({'id': 'unrelated-added', 'name_by_user': 'New'})
        items[1] = replace(items[1], raw=raw(document),
                           identity=(items[1].identity[0], items[1].identity[1] + 20, items[1].identity[2]))
        after = tuple(items)
        pending = await reopened(f)
        with self.assertRaisesRegex(receipts.RegistryReceiptError, 'unknown_unresolved_intent'):
            pending.expected(ctx, after)
        await f['chain'].complete(intent, ctx, before, after, mutation=mutation, audit=audit)
        fresh = await reopened(f)
        fresh.expected(context(f, 0, ['verified', 'pending', 'pending']), after)
        self.assertEqual(fresh.accepted_documents()['core.device_registry'], document)

    async def test_active_device_effect_with_foreign_device_update_replays(self):
        f = await fixture(version='2026.11.1')
        items = f['observations']
        for index in (0, 1):
            phases = ['verified' if i < index else 'intent' if i == index else 'pending'
                      for i in range(3)]
            ctx = context(f, index, phases)
            intent = await f['chain'].begin(ctx, items)
            after, mutation, audit = effect(items, f['changes'][index])
            await f['chain'].complete(intent, ctx, items, after, mutation=mutation, audit=audit)
            items = after
        ctx = context(f, 2, ['verified', 'verified', 'intent'])
        intent = await f['chain'].begin(ctx, items)
        changed, mutation, audit = effect(items, f['changes'][2])
        result = list(changed)
        document = json.loads(result[1].raw)
        document['data']['devices'][1]['name_by_user'] = 'Independent'
        result[1] = replace(result[1], raw=raw(document))
        after = tuple(result)
        audit = replace(audit, result_sha256=sha(after[1].raw))
        await f['chain'].complete(intent, ctx, items, after, mutation=mutation, audit=audit)
        fresh = await reopened(f)
        fresh.expected(context(f, 2, ['verified', 'verified', 'verified']), after)
        self.assertEqual(fresh.accepted_documents()['core.device_registry'], document)

    async def test_active_device_confounds_keep_intent_unknown(self):
        for confound in ('selected', 'member', 'collision', 'shape', 'config', 'missing_return'):
            with self.subTest(confound=confound):
                f = await fixture(version='2026.11.1', device_collision_token=confound == 'collision')
                items = f['observations']
                for index in (0, 1):
                    phases = ['verified' if i < index else 'intent' if i == index else 'pending'
                              for i in range(3)]
                    ctx = context(f, index, phases)
                    intent = await f['chain'].begin(ctx, items)
                    after, mutation, audit = effect(items, f['changes'][index])
                    await f['chain'].complete(intent, ctx, items, after, mutation=mutation, audit=audit)
                    items = after
                ctx = context(f, 2, ['verified', 'verified', 'intent'])
                intent = await f['chain'].begin(ctx, items)
                changed, mutation, audit = effect(items, f['changes'][2])
                result = list(changed)
                document = json.loads(result[1].raw)
                foreign = document['data']['devices'][1]
                foreign['name_by_user'] = 'Independent'
                if confound == 'selected':
                    document['data']['devices'][0]['name_by_user'] = 'Not the returned value'
                elif confound == 'member':
                    foreign['via_device_id'] = 'device'
                elif confound == 'collision':
                    foreign['identifiers'] = [['input_boolean', 'selected-token']]
                elif confound == 'shape':
                    foreign['unknown_native_field'] = True
                result[1] = replace(result[1], raw=raw(document))
                if confound == 'config':
                    config = json.loads(result[2].raw)
                    config['data']['entries'][0]['title'] = 'Changed'
                    result[2] = replace(result[2], raw=raw(config))
                if confound == 'missing_return':
                    mutation = None
                after = tuple(result)
                audit = replace(audit, result_sha256=sha(after[1].raw))
                with self.assertRaises((receipts.RegistryReceiptError, transition.RegistryTransitionError)):
                    await f['chain'].complete(intent, ctx, items, after, mutation=mutation, audit=audit)
                fresh = await reopened(f)
                with self.assertRaisesRegex(receipts.RegistryReceiptError, 'unknown_unresolved_intent'):
                    fresh.expected(ctx, after)

    async def test_active_foreign_device_confounds_remain_unknown(self):
        for kind in ('selected', 'unknown', 'member', 'config'):
            with self.subTest(kind=kind):
                f = await fixture(version='2026.11.1')
                ctx = context(f, 0, ['intent', 'pending', 'pending'])
                before = f['observations']
                intent = await f['chain'].begin(ctx, before)
                changed, mutation, audit = effect(before, f['changes'][0])
                items = list(changed)
                index = 2 if kind == 'config' else 1
                document = json.loads(items[index].raw)
                if kind == 'selected':
                    document['data']['devices'][0]['name_by_user'] = 'Changed'
                elif kind == 'unknown':
                    document['data']['devices'][1]['unknown_field'] = 'Changed'
                elif kind == 'member':
                    document['data']['devices'][1]['via_device_id'] = 'device'
                else:
                    document['data']['entries'][0]['title'] = 'Changed'
                items[index] = replace(items[index], raw=raw(document),
                    identity=(items[index].identity[0], items[index].identity[1] + 20,
                              items[index].identity[2]))
                after = tuple(items)
                with self.assertRaises((receipts.RegistryReceiptError, transition.RegistryTransitionError)):
                    await f['chain'].complete(intent, ctx, before, after, mutation=mutation, audit=audit)
                fresh = await reopened(f)
                with self.assertRaisesRegex(receipts.RegistryReceiptError, 'unknown_unresolved_intent'):
                    fresh.expected(ctx, after)

    async def test_foreign_device_between_completed_and_later_intent(self):
        from unittest.mock import patch
        observation_module = importlib.import_module(PACKAGE + '.native_input_observation')
        f = await fixture(version='2026.11.1')
        ctx = context(f, 0, ['intent', 'pending', 'pending'])
        before = f['observations']
        intent = await f['chain'].begin(ctx, before)
        after, mutation, audit = effect(before, f['changes'][0])
        await f['chain'].complete(intent, ctx, before, after, mutation=mutation, audit=audit)
        items = list(after)
        document = json.loads(items[1].raw)
        document['data']['devices'].append({'id': 'later-unrelated', 'name_by_user': 'New'})
        items[1] = replace(items[1], raw=raw(document),
                           identity=(items[1].identity[0], items[1].identity[1] + 20, items[1].identity[2]))
        items = tuple(items)
        observed = observation_module.NativeInputObservation(f['chain'].baseline.receipt_json,
            '2026.11.1', tuple(baseline.NativeInputFile(item.key, item.raw, item.identity,
                baseline._json(json.loads(item.raw)['data'])) for item in items))
        async def observe(*args, **kwargs):
            return observed
        next_context = context(f, 1, ['verified', 'intent', 'pending'])
        with patch.object(observation_module, 'async_observe_native_inputs', observe):
            self.assertTrue(await f['chain'].accept_foreign_device_before_first_intent(
                object(), guard=lambda: None, context=next_context))
        next_intent = await f['chain'].begin(next_context, items)
        final, mutation, audit = effect(items, f['changes'][1])
        await f['chain'].complete(next_intent, next_context, items, final, mutation=mutation, audit=audit)
        fresh = await reopened(f)
        fresh.expected(context(f, 1, ['verified', 'verified', 'pending']), final)
        self.assertEqual(fresh.accepted_documents()['core.device_registry'], document)

    async def test_foreign_device_event_rejects_unqualified_plan_options(self):
        for field, value in (('required_scopes', ('registry', 'yaml')),
                             ('verification_adapters', ('registry', 'yaml'))):
            with self.subTest(field=field):
                f = await fixture(version='2026.11.1')
                f['chain'].plan = replace(f['plan'], **{field: value})
                with self.assertRaisesRegex(receipts.RegistryReceiptError, 'foreign_device_scope_invalid'):
                    await f['chain'].accept_foreign_device_before_first_intent(object(), guard=lambda: None)
                self.assertEqual(len(f['store'].rows), 1)

    async def test_lost_save_ack_poisons_existing_prepared_store_fresh_reads_only(self):
        for lost_at in ('intent', 'receipt'):
            with self.subTest(lost_at=lost_at):
                f = await fixture()
                ctx = context(f, 0, ['intent', 'pending', 'pending'])
                if lost_at == 'intent':
                    f['sidecar_disk'].lose_ack = True
                    with self.assertRaises(OSError):
                        await f['chain'].begin(ctx, f['observations'])
                else:
                    intent = await f['chain'].begin(ctx, f['observations'])
                    result, mutation, audit = effect(f['observations'], f['changes'][0])
                    f['sidecar_disk'].lose_ack = True
                    with self.assertRaises(OSError):
                        await f['chain'].complete(intent, ctx, f['observations'], result,
                                                  mutation=mutation, audit=audit)
                self.assertIsNone(f['preparations'].plans)
                self.assertTrue(f['store'].poisoned)
                with self.assertRaises(ValueError):
                    f['preparations'].resolve('change-0', f['digests']['change-0'])
                current = await reopened(f)
                self.assertFalse(current.writable)
                if lost_at == 'receipt':
                    stable = context(f, 0, ['verified', 'pending', 'pending'])
                    current.expected(stable, result)
                with self.assertRaises(ValueError):
                    await current.begin(ctx, f['observations'])

    async def test_receipt_storage_does_not_duplicate_full_document(self):
        sizes = []
        for padding in (0, 2 * 1024 * 1024):
            f = await fixture(padding)
            ctx = context(f, 0, ['intent', 'pending', 'pending'])
            intent = await f['chain'].begin(ctx, f['observations'])
            result, mutation, audit = effect(f['observations'], f['changes'][0])
            await f['chain'].complete(intent, ctx, f['observations'], result,
                                      mutation=mutation, audit=audit)
            sizes.append(len(json.dumps(f['sidecar_disk'].value)))
            self.assertLess(sizes[-1], 16000)
        self.assertEqual(sizes[0], sizes[1])
        self.assertGreater(receipts.MAX_EVENTS, 1 + 4 * 584)

    async def test_gap_refusals_do_not_create_events(self):
        f = await fixture()
        for adapter, causes in (('helper', ()), ('yaml', ()), ('unknown', ()),
                                 ('registry', ('step-0',))):
            steps = list(f['plan'].steps)
            steps[1] = replace(steps[1], adapter=adapter, caused_by=causes)
            plan = replace(f['plan'], steps=tuple(steps), verification_adapters=('registry', adapter))
            with self.assertRaisesRegex(ValueError, 'gap_'):
                await receipts.RegistryReceiptChain.start(f['store'], 'new-operation',
                           plan, f['receipt'], f['digests'])
        self.assertEqual(len(f['store'].rows), 1)

    async def test_reopen_rejects_stored_audit_intent_and_preparation_mismatches(self):
        for variation in ('audit', 'intent', 'preparation', 'source_chain', 'digest'):
            with self.subTest(variation=variation):
                f = await fixture()
                ctx = context(f, 0, ['intent', 'pending', 'pending'])
                intent = await f['chain'].begin(ctx, f['observations'])
                result, mutation, audit = effect(f['observations'], f['changes'][0])
                ref = await f['chain'].complete(intent, ctx, f['observations'], result,
                                                 mutation=mutation, audit=audit)
                row = f['sidecar_disk'].value['events'][ref[0]]
                if variation == 'audit':
                    row['payload']['audit']['modified_at_after'] = 'foreign'
                elif variation == 'intent':
                    row['payload']['intent'][1] = '0' * 64
                elif variation == 'preparation':
                    row['payload']['binding']['prepared_digest'] = '0' * 64
                elif variation == 'source_chain':
                    row['payload']['source_chain'] = '0' * 64
                if variation != 'digest':
                    row['digest'] = prepared.canonical(row['payload'])[1]
                else:
                    row['digest'] = '0' * 64
                with self.assertRaises(ValueError):
                    await reopened(f)

    async def test_reopen_revalidates_semantic_delta_not_just_stored_digests(self):
        # Model a malformed persisted receipt from a faulty writer. Even with
        # internally consistent hashes, immutable preparation still limits it.
        f = await fixture()
        ctx = context(f, 0, ['intent', 'pending', 'pending'])
        intent = await f['chain'].begin(ctx, f['observations'])
        result, mutation, audit = effect(f['observations'], f['changes'][0])
        ref = await f['chain'].complete(intent, ctx, f['observations'], result,
                                      mutation=mutation, audit=audit)
        row = f['sidecar_disk'].value['events'][ref[0]]
        payload = row['payload']
        document = json.loads(result[0].raw)
        target = next(r for r in document['data']['entities'] if r['id'] == 'one')
        target['opaque'] = {'foreign': True}
        payload['mutation']['after_json'] = json.dumps(target)
        summary = payload['result'][receipts.KEYS[0]]
        summary['document_sha256'] = sha(transition._json(document))
        summary['sha256'] = sha(raw(document))
        payload['audit']['result_sha256'] = summary['sha256']
        row['digest'] = prepared.canonical(payload)[1]
        with self.assertRaises(ValueError):
            await reopened(f)


if __name__ == '__main__':
    unittest.main()
