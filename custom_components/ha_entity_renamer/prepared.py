"""Private immutable server preparations for migration and crash recovery.

Only trusted backend planners create these payloads. Clients receive IDs/digests,
never arbitrary config patches or local filesystem paths. Retention must preserve
all preparations referenced by an unresolved journal operation.
"""
from __future__ import annotations

import asyncio
import base64
from copy import deepcopy
import hashlib
import inspect
from dataclasses import asdict
import json
import re
import zlib

_ID = re.compile(r'[A-Za-z0-9_-]{1,80}\Z')
_MAX_PLANS = 1000
_MAX_BYTES = 60 * 1024 * 1024
# Bound the expanded composition independently; persisted envelopes keep the 60 MiB limit.
_MAX_COMPOSITION_BYTES = 192 * 1024 * 1024


def _canonical_bytes(value):
    """Validate and bound the exact canonical JSON bytes for each call."""
    from .reference_planner import Context, Consumer, Limits, plan_references
    checked = plan_references(value, {}, Context(Consumer.AUTOMATION, ()),
                              limits=Limits(max_string_length=_MAX_BYTES)).value
    raw = json.dumps(checked, sort_keys=True, separators=(',', ':'), allow_nan=False)
    encoded = raw.encode()
    if len(encoded) > _MAX_BYTES:
        raise ValueError('preparation_size_limit')
    return encoded


def canonical(value):
    """Bound a detached JSON tree before serialization/hashing/storage."""
    raw = _canonical_bytes(value)
    return json.loads(raw), hashlib.sha256(raw).hexdigest()


def canonical_digest(value):
    """Hash freshly validated canonical bytes without rebuilding the JSON tree."""
    return hashlib.sha256(_canonical_bytes(value)).hexdigest()


def decode(value):
    if (type(value) is not dict or set(value) != {'schema', 'plans'}
            or value['schema'] != 1 or type(value['plans']) is not dict
            or len(value['plans']) > _MAX_PLANS):
        raise ValueError('invalid_preparations')
    result = {}
    for key, row in value['plans'].items():
        if (type(key) is not str or not _ID.fullmatch(key) or type(row) is not dict
                or set(row) != {'digest', 'payload'}):
            raise ValueError('invalid_preparation')
        payload, digest = canonical(row['payload'])
        if row['digest'] != digest:
            raise ValueError('preparation_digest_mismatch')
        result[key] = {'digest': digest, 'payload': payload}
    return result


def _composition_bytes(value):
    """Apply the same input traversal as ordinary prepared payloads, with a bounded expansion."""
    from .reference_planner import Context, Consumer, Limits, plan_references
    checked = plan_references(value, {}, Context(Consumer.AUTOMATION, ()),
                              limits=Limits(max_string_length=_MAX_BYTES)).value
    raw = json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
    if len(raw) > _MAX_COMPOSITION_BYTES:
        raise ValueError('composition_size_limit')
    if json.dumps(checked, sort_keys=True, separators=(',', ':'), allow_nan=False).encode() != raw:
        raise ValueError('composition_canonical_mismatch')
    return raw


def composition_wire(payload, expected_digest):
    """Authenticate the exact stored envelope before decoding its composition."""
    if type(payload) is not dict or canonical_digest(payload) != expected_digest:
        raise ValueError('composition_envelope_mismatch')
    if payload.get('schema') != 4:
        return payload.get('composition')
    if (set(payload) != {'kind', 'schema', 'codec', 'baseline_digest', 'encoding', 'composition_codec'}
            or payload.get('kind') != 'native_input_baseline' or payload.get('encoding') != 'zlib+base64'
            or type(payload['composition_codec']) is not str):
        raise ValueError('composition_envelope_invalid')
    compressed = base64.b64decode(payload['composition_codec'], validate=True)
    decoder = zlib.decompressobj()
    try:
        expanded = decoder.decompress(compressed, _MAX_COMPOSITION_BYTES + 1)
    except zlib.error:
        raise ValueError('composition_codec_invalid') from None
    if (len(expanded) > _MAX_COMPOSITION_BYTES or not decoder.eof
            or decoder.unused_data or decoder.unconsumed_tail):
        raise ValueError('composition_codec_invalid')
    from .persistence import _pairs, _constant
    composition = json.loads(expanded, object_pairs_hook=_pairs, parse_constant=_constant)
    if type(composition) is not dict or _composition_bytes(composition) != expanded:
        raise ValueError('composition_codec_invalid')
    return composition


def _native_payload(baseline, composition):
    """Pure codec work on detached inputs; no Store or Home Assistant access."""
    from .native_input_baseline import encode_baseline
    raw = encode_baseline(baseline)
    native_digest = hashlib.sha256(b'ha-entity-renamer/native-input-baseline/v1\x00' + raw).hexdigest()
    payload = {'kind': 'native_input_baseline', 'schema': 1,
               'codec': base64.b64encode(raw).decode('ascii'), 'baseline_digest': native_digest}
    if composition is not None:
        from .native_template_composition import encode_composition
        payload.update(schema=2, composition=encode_composition(composition, baseline))
    size = len(json.dumps(payload, sort_keys=True, separators=(',', ':'),
                          allow_nan=False).encode())
    if size > _MAX_BYTES:
        payload.update(schema=3, encoding='zlib+base64',
                       codec=base64.b64encode(zlib.compress(raw)).decode('ascii'))
        size = len(json.dumps(payload, sort_keys=True, separators=(',', ':'),
                              allow_nan=False).encode()) if composition is not None else 0
    if composition is not None and size > _MAX_BYTES:
        composition_raw = _composition_bytes(payload.pop('composition'))
        payload.update(schema=4, composition_codec=base64.b64encode(zlib.compress(composition_raw)).decode('ascii'))
    return payload, native_digest


def _check_sync_guard(guard):
    value = guard()
    if inspect.isawaitable(value):
        if inspect.iscoroutine(value):
            value.close()
        raise ValueError('synchronous_guard_required')
    if value is not None and value is not True:
        raise ValueError('guard_rejected')


class PreparedStore:
    def __init__(self, store):
        self.store = store
        self.plans = None
        self.lock = asyncio.Lock()

    async def initialize(self):
        async with self.lock:
            if self.plans is not None:
                raise ValueError('preparations_already_initialized')
            raw, exists = await self.store.load()
            self.plans = decode(raw) if exists else {}

    def _ready(self):
        if self.plans is None:
            raise ValueError('preparations_unavailable')

    def resolve(self, plan_id, expected_digest):
        """Resolve only immutable content bound to a server-produced plan digest."""
        self._ready()
        row = self.plans.get(plan_id)
        if row is None or row['digest'] != expected_digest:
            raise ValueError('preparation_not_found_or_changed')
        return deepcopy(row['payload'])

    async def create_native_inputs(self, preparation_id, baseline, *, composition=None, hass=None, guard=None):
        """Persist one full batch baseline BEFORE constructing its Plan.

        Caller must capture once under the coordinator/editor locks before any
        effect. This does not refresh inputs or upgrade a legacy preparation.
        Only the opaque returned tuple belongs in Plan.native_inputs.
        """
        if hass is None:
            payload, native_digest = _native_payload(baseline, composition)
            digest = await self.create(preparation_id, payload)
        else:
            from .native_input_baseline import _drained, pinned_original_inputs
            from .native_registry_receipts import _freeze_json, _exact_json_equal
            if not callable(guard):
                raise ValueError('synchronous_guard_required')
            def scope():
                _check_sync_guard(guard)
            scope()
            baseline_snapshot = _freeze_json(asdict(baseline))
            composition_snapshot = None if composition is None else _freeze_json(asdict(composition))
            detached_baseline, detached_composition = deepcopy(baseline), deepcopy(composition)
            async with pinned_original_inputs(hass, baseline.receipt, guard=scope) as (observed, verify):
                if observed != baseline:
                    raise ValueError('native_input_preparation_changed')
                payload, native_digest = await _drained(hass.async_add_executor_job,
                    lambda: _native_payload(detached_baseline, detached_composition))
                def admission():
                    scope()
                    if (not _exact_json_equal(asdict(baseline), baseline_snapshot)
                            or (composition is not None and not _exact_json_equal(
                                asdict(composition), composition_snapshot))):
                        raise ValueError('native_input_preparation_changed')
                admission()
                digest = await self.create(preparation_id, payload, guard=admission, async_guard=verify)
        return (preparation_id, digest, native_digest)

    def _resolve_native_payload(self, reference):
        """One strict reader for old bytes and the bounded compressed envelope."""
        from .native_input_baseline import decode_baseline, MAX_ENCODED_BYTES
        from .transaction import validate_native_input_ref, Refused
        try:
            validate_native_input_ref(reference)
        except Refused:
            raise ValueError('invalid_native_input_reference') from None
        payload = self.resolve(reference[0], reference[1])
        if (type(payload) is not dict or canonical_digest(payload) != reference[1]
                or type(payload.get('schema')) is not int
                or payload['schema'] not in (1, 2, 3, 4)):
            raise ValueError()
        schema = payload['schema']
        keys = {'kind', 'schema', 'codec', 'baseline_digest'}
        if schema == 2 or schema == 3 and 'composition' in payload:
            keys.add('composition')
        if schema in (3, 4):
            keys.add('encoding')
        if schema == 4:
            keys.add('composition_codec')
        if (set(payload) != keys or payload['kind'] != 'native_input_baseline'
                or payload['baseline_digest'] != reference[2]
                or type(payload['codec']) is not str):
            raise ValueError()
        raw = base64.b64decode(payload['codec'], validate=True)
        if schema in (3, 4):
            if payload['encoding'] != 'zlib+base64':
                raise ValueError()
            # max_length bounds allocation. Do not use flush(): its length is
            # only an initial buffer size, not a bound on decompressed output.
            # eof plus both tails reject truncation, trailing and second streams.
            decoder = zlib.decompressobj()
            try:
                raw = decoder.decompress(raw, MAX_ENCODED_BYTES)
            except zlib.error:
                raise ValueError() from None
            if not decoder.eof or decoder.unused_data or decoder.unconsumed_tail:
                raise ValueError()
        if schema == 4:
            payload = {**payload, 'composition': composition_wire(payload, reference[1])}
        baseline = decode_baseline(raw)
        if baseline.digest != reference[2]:
            raise ValueError()
        # Native decode validates the EXACT original uncompressed canonical
        # codec. Compressed bytes need not be identical across zlib versions.
        return payload, baseline

    def resolve_native_inputs(self, reference, original_receipt):
        """Reopen exact immutable bytes and ORIGINAL receipt, without HA effects."""
        from .native_input_baseline import assert_baseline_receipt
        try:
            payload, baseline = self._resolve_native_payload(reference)
            assert_baseline_receipt(baseline, original_receipt)
            if 'composition' in payload:
                from .native_template_composition import decode_composition
                decode_composition(payload['composition'], baseline)
            return baseline
        except (ValueError, TypeError, KeyError):
            raise ValueError('native_input_preparation_rejected') from None

    def resolve_composition(self, reference):
        """Strict private reopen; a composition remains required for reverse.

        The composition is already pinned by Plan.native_inputs[1]. The caller
        still needs actual current IO/authorization; decoding grants no writer.
        """
        from .native_template_composition import decode_composition
        try:
            payload, baseline = self._resolve_native_payload(reference)
            composition = decode_composition(payload['composition'], baseline)
            return baseline, composition
        except (ValueError, TypeError, KeyError):
            raise ValueError('native_input_composition_rejected') from None

    async def async_resolve_composition(self, reference, *, hass, guard, receipt):
        """Decode detached bytes while original physical descriptors stay pinned."""
        from .native_input_baseline import _drained, pinned_original_inputs
        def scope():
            _check_sync_guard(guard)
        scope()
        reference = tuple(reference)
        payload = self.resolve(reference[0], reference[1])
        def decode_detached():
            isolated = PreparedStore(None)
            isolated.plans = {reference[0]: {'digest': reference[1], 'payload': payload}}
            return isolated.resolve_composition(reference)
        async with pinned_original_inputs(hass, receipt, guard=scope) as (observed, verify):
            baseline, composition = await _drained(hass.async_add_executor_job, decode_detached)
            if observed != baseline:
                raise ValueError('native_input_preparation_changed')
            await verify()
            scope()
            current = self.resolve(reference[0], reference[1])
            if canonical_digest(current) != reference[1]:
                raise ValueError('native_input_preparation_changed')
            return baseline, composition

    async def create(self, plan_id, payload, *, guard=None, async_guard=None):
        if type(plan_id) is not str or not _ID.fullmatch(plan_id):
            raise ValueError('invalid_preparation_id')
        payload, digest = canonical(payload)
        async with self.lock:
            if async_guard is not None:
                await async_guard()
            if guard is not None:
                guard()
            self._ready()
            previous = self.plans.get(plan_id)
            if previous is not None:
                if previous != {'digest': digest, 'payload': payload}:
                    raise ValueError('immutable_preparation_conflict')
                return digest
            if len(self.plans) >= _MAX_PLANS:
                raise ValueError('preparation_retention_limit')
            updated = {**self.plans, plan_id: {'digest': digest, 'payload': payload}}
            try:
                await self.store.save({'schema': 1, 'plans': updated})
            except BaseException:
                # The file may contain the new plan. Recovery reopens it;
                # this runtime must never pretend its stale memory is current.
                self.plans = None
                raise
            self.plans = updated
            return digest


def native_prepared_store(hass):
    from homeassistant.helpers.storage import Store
    from .persistence import VerifiedStore
    key = 'ha_entity_renamer.prepared'
    writer = Store(hass, 1, key, private=True, minor_version=1, atomic_writes=True)
    return PreparedStore(VerifiedStore(hass.config.path('.storage', key), key,
        writer.async_save, hass.async_add_executor_job))


def encode_change(change):
    """Explicit codecs; never deserialize arbitrary classes from a client field."""
    from dataclasses import asdict
    from .native_registry import PreparedRegistryChange
    from .lovelace_native import PreparedDashboard
    from .energy_native import PreparedEnergy
    from .helper_transaction import PreparedHelper
    from .yaml_transaction import PreparedYAML
    from .native_template_state_yaml import PreparedTemplateStateYAML, PreparedMixedTemplateStateYAML, PreparedMixedPowercalcYAML
    if type(change).__module__ == __package__ + '.native_external_yaml':
        from .native_external_yaml import PreparedExternalStateYAML
        if type(change) is not PreparedExternalStateYAML:
            raise ValueError('unsupported_prepared_change')
        change.checked()
        return canonical(json.loads(json.dumps({'kind': 'template_external_state_yaml',
            'data': asdict(change)}, allow_nan=False)))[0]
    if type(change).__module__ == __package__ + '.powercalc_group_metadata':
        from .powercalc_group_metadata import PreparedPowercalcGroupMetadata
        if type(change) is not PreparedPowercalcGroupMetadata:
            raise ValueError('unsupported_prepared_change')
        change.plan()
        return canonical(json.loads(json.dumps({'kind': 'powercalc_group_metadata',
            'data': asdict(change)}, allow_nan=False)))[0]
    if type(change).__module__ == __package__ + '.powercalc_prepared_yaml':
        from .powercalc_prepared_yaml import PreparedPowercalcYAML
        if type(change) is not PreparedPowercalcYAML:
            raise ValueError('unsupported_prepared_change')
        change.checked()
        return canonical(json.loads(json.dumps({'kind': 'powercalc_yaml',
            'data': asdict(change)}, allow_nan=False)))[0]
    kinds = { PreparedMixedPowercalcYAML: 'template_powercalc_yaml', PreparedMixedTemplateStateYAML: 'template_mixed_state_yaml', PreparedTemplateStateYAML: 'template_state_yaml', PreparedRegistryChange: 'registry', PreparedDashboard: 'dashboard', PreparedEnergy: 'energy', PreparedHelper: 'helper', PreparedYAML: 'yaml'}
    if type(change) in (PreparedYAML, PreparedTemplateStateYAML, PreparedMixedTemplateStateYAML, PreparedMixedPowercalcYAML):
        change.checked()
    if type(change) is PreparedHelper:
        change.plan()
    if type(change) not in kinds:
        raise ValueError('unsupported_prepared_change')
    return canonical(json.loads(json.dumps({'kind': kinds[type(change)],
        'data': asdict(change)}, allow_nan=False)))[0]


def decode_change(row):
    from .native_registry import PreparedRegistryChange
    from .lovelace_native import Dashboard, Snapshot, PreparedDashboard, revision
    from .energy_native import EnergySnapshot, PreparedEnergy
    if type(row) is not dict or set(row) != {'kind', 'data'} or type(row['data']) is not dict:
        raise ValueError('invalid_prepared_change')
    data = deepcopy(row['data'])
    if row['kind'] == 'template_external_state_yaml':
        from .native_external_yaml import decode_external_state_yaml
        return decode_external_state_yaml(data)
    if row['kind'] == 'powercalc_group_metadata':
        from .powercalc_group_metadata import PreparedPowercalcGroupMetadata
        change = PreparedPowercalcGroupMetadata(**data)
        change.plan()
        return change
    if row['kind'] == 'powercalc_yaml':
        from .powercalc_prepared_yaml import decode_powercalc_yaml
        return decode_powercalc_yaml(data)
    if row['kind'] == 'template_powercalc_yaml':
        from .native_template_state_yaml import decode_mixed_powercalc_yaml
        return decode_mixed_powercalc_yaml(data)
    if row['kind'] == 'template_mixed_state_yaml':
        from .native_template_state_yaml import decode_mixed_template_state_yaml
        return decode_mixed_template_state_yaml(data)
    if row['kind'] == 'template_state_yaml':
        from .native_template_state_yaml import decode_template_state_yaml
        return decode_template_state_yaml(data)
    if row['kind'] == 'yaml':
        from .yaml_transaction import decode_yaml
        return decode_yaml(data)
    if row['kind'] == 'registry':
        return PreparedRegistryChange(**data)
    if row['kind'] == 'helper':
        from .helper_transaction import PreparedHelper
        change = PreparedHelper(**data)
        change.plan()
        return change
    if row['kind'] not in ('dashboard', 'energy'):
        raise ValueError('unsupported_prepared_change')
    before = data.pop('before')
    identity = before['file_identity']
    if identity is not None:
        if (type(identity) is not list or len(identity) != 3
                or type(identity[0]) is not int or type(identity[1]) is not int
                or type(identity[2]) is not str):
            raise ValueError('invalid_prepared_file_identity')
        before['file_identity'] = tuple(identity)
    if row['kind'] == 'dashboard':
        before['dashboard'] = Dashboard(**before['dashboard'])
        snapshot = Snapshot(**before)
        if revision(snapshot.config) != snapshot.revision:
            raise ValueError('invalid_prepared_revision')
        change = PreparedDashboard(snapshot, **data)
    else:
        snapshot = EnergySnapshot(**before)
        if revision(snapshot.value) != snapshot.revision:
            raise ValueError('invalid_prepared_revision')
        change = PreparedEnergy(snapshot, **data)
    if revision(change.after) != change.after_revision:
        raise ValueError('invalid_prepared_revision')
    return change
