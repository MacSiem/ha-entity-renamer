"""Private native/YAML intent/receipt sidecar; no HA effects or grants.

Trusted callers supply durable PhaseContext, independently authenticated raw
observations and the actual synchronous NativeRegistryMutation return. These
Python types establish neither provenance, authorization nor exclusion. Keep
coordinator/editor locks and the external lease throughout every await.

One original NativeInputBaseline stays in PreparedStore. Sidecar events contain
only exact target rows, refs, hashes and identities. Full expected documents are
reconstructed from that baseline and accepted immutable receipts, NEVER current.
Reopened chains are read-only, including lost-ACK recovery. An unresolved intent
remains UNKNOWN: this module has no replay or result-only reconciliation API.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict, dataclass
import asyncio
import base64
import hashlib
import inspect
import json
import re
import stat
from typing import TYPE_CHECKING

from .installed_cost_trace import trace_call
from .native_registry import NativeRegistryMutation, PreparedRegistryChange
from .native_registry_transition import (
    NativeRegistryEffectAudit, prepared_registry_digest,
    validate_registry_transition, _loads, _json,
)
from .helper_native import NativeConfigMutation
from .helper_transaction import PreparedHelper
from .powercalc_group_metadata import PreparedPowercalcGroupMetadata, assert_original_group
from .native_config_transition import (
    NativeConfigEffectAudit, prepared_helper_digest, validate_config_transition,
    _projection as _config_projection,
)
from .prepared import PreparedStore, canonical, canonical_digest, decode_change
from .transaction import PhaseContext, Plan
from .yaml_transaction import PreparedYAML
from .accepted_input_state import AcceptedInputState, initial_sources, fold_yaml_calls

if TYPE_CHECKING:
    from .yaml_validation import ValidationReceipt

KEYS = ('core.entity_registry', 'core.device_registry', 'core.config_entries')
MAX_EVENTS = 4096  # 584 forward + reverse steps: 2337 events, including root.
_MAX_CACHED_EVENT_NODES = 32768  # Large chains retain the original hash path.


def _is_powercalc_yaml(change):
    from .native_template_state_yaml import PreparedMixedPowercalcYAML
    if type(change) is PreparedMixedPowercalcYAML:
        return True
    if type(change).__module__ != __package__ + '.powercalc_prepared_yaml':
        return False
    from .powercalc_prepared_yaml import PreparedPowercalcYAML
    return type(change) is PreparedPowercalcYAML


def _assert_powercalc_yaml(chain, change):
    from .powercalc_prepared_yaml import assert_powercalc_yaml_composition
    assert_powercalc_yaml_composition(chain, change)


class RegistryReceiptError(ValueError):
    """Sanitized refusal; never contains private document contents."""


def native_registry_receipt_store(hass, preparations):
    """Create one private native sidecar; caller owns initialization and locks."""
    from homeassistant.helpers.storage import Store
    from .persistence import VerifiedStore
    key = 'ha_entity_renamer.registry_receipts'
    writer = Store(hass, 1, key, private=True, minor_version=1, atomic_writes=True)
    return RegistryReceiptStore(VerifiedStore(hass.config.path('.storage', key), key,
        writer.async_save, hass.async_add_executor_job), preparations)


def _fail(reason):
    raise RegistryReceiptError('registry_receipt_' + reason) from None


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _digest(value):
    return canonical_digest(value)


def _freeze_json(value):
    """Freeze a previously validated JSON tree into immutable builtins."""
    if type(value) is dict:
        return (dict, tuple((key, _freeze_json(child)) for key, child in value.items()))
    if type(value) in (list, tuple):
        return (type(value), tuple(_freeze_json(child) for child in value))
    return (type(value), value)


def _exact_json_equal(value, evidence):
    """Compare every node, including scalar types, against validated evidence."""
    pending = [(value, evidence)]
    while pending:
        current, (kind, original) = pending.pop()
        if type(current) is not kind:
            return False
        if kind is dict:
            if (len(current) != len(original)
                    or any(type(key) is not str for key in current)):
                return False
            for key, child in original:
                if key not in current:
                    return False
                pending.append((current[key], child))
        elif kind in (list, tuple):
            if len(current) != len(original):
                return False
            pending.extend(zip(current, original))
        elif kind is float:
            # JSON distinguishes -0.0 and 0.0 even though Python equality does
            # not. Retain that distinction and still reject NaN as before.
            if current != original or current.hex() != original.hex():
                return False
        elif current != original:
            return False
    return True


def _bounded_event_snapshot(rows):
    """Bound cache overhead; oversized valid chains use the original path."""
    pending = [rows]
    count = 0
    while pending:
        value = pending.pop()
        count += 1
        if count > _MAX_CACHED_EVENT_NODES:
            return None
        if type(value) is dict:
            if len(pending) + len(value) > _MAX_CACHED_EVENT_NODES - count:
                return None
            pending.extend(value.values())
        elif type(value) in (list, tuple):
            if len(pending) + len(value) > _MAX_CACHED_EVENT_NODES - count:
                return None
            pending.extend(value)
    return _freeze_json(rows)


def _event_id(value):
    # Derived PRIVATE STORAGE keys, never generated transaction operation IDs.
    return 'rr-' + _digest(value)


class RegistryReceiptStore:
    """Dedicated immutable sidecar over VerifiedStore's load/save interface.

PreparedStore has a 1000-preparation retention cap, insufficient for two events
per step at 584 entities. This separate private envelope uses the same 60 MiB
canonical bound, with 4096 events. Caller must supply one exclusively owned
VerifiedStore and serialize across processes; this lock is process-local only.
Any uncertain save permanently poisons this instance AND its PreparedStore.
"""

    def __init__(self, verified_store, preparations: PreparedStore):
        self.store = verified_store
        self.preparations = preparations
        self.rows = None
        self.poisoned = False
        self.lock = asyncio.Lock()

    async def initialize(self) -> None:
        async with self.lock:
            if self.rows is not None or self.poisoned:
                _fail('store_unavailable')
            raw, exists = await self.store.load()
            if not exists:
                self.rows = {}
                return
            canonical(raw)
            if (type(raw) is not dict or set(raw) != {'schema', 'events'}
                    or type(raw['schema']) is not int or raw['schema'] != 1
                    or type(raw['events']) is not dict or len(raw['events']) > MAX_EVENTS):
                _fail('store_invalid')
            for key, row in raw['events'].items():
                if (type(key) is not str or not re.fullmatch(r'rr-[0-9a-f]{64}', key)
                        or type(row) is not dict or set(row) != {'digest', 'payload'}
                        or row['digest'] != _digest(row['payload'])):
                    _fail('store_invalid')
            self.rows = deepcopy(raw['events'])

    def _ready(self):
        if self.rows is None or self.poisoned:
            _fail('store_unavailable')
        self.preparations._ready()

    def read(self, key: str) -> dict | None:
        self._ready()
        return deepcopy(self.rows.get(key))

    async def create(self, key: str, payload: dict, *, guard=None, async_guard=None) -> tuple[str, str]:
        if type(key) is not str or not re.fullmatch(r'rr-[0-9a-f]{64}', key):
            _fail('event_key_invalid')
        payload, digest = canonical(payload)
        async with self.lock:
            if async_guard is not None:
                await async_guard()
            if guard is not None:
                guard()
            self._ready()
            if key in self.rows:
                _fail('event_exists_no_replay')
            if len(self.rows) >= MAX_EVENTS:
                _fail('event_limit')
            updated = {**self.rows, key: {'digest': digest, 'payload': payload}}
            envelope = {'schema': 1, 'events': updated}
            canonical(envelope)  # Enforce the aggregate 60 MiB limit before IO.
            try:
                await self.store.save(envelope)
            except BaseException:
                self.rows = None
                self.poisoned = True
                self.preparations.plans = None
                raise
            self.rows = updated
            return (key, digest)


@dataclass(frozen=True)
class RegistryRawObservation:
    """Caller-authenticated durable raw read, with dev/inode/full st_mode."""
    key: str
    raw: bytes
    identity: tuple[int, int, int]


@dataclass(frozen=True)
class RegistryIntent:
    """A successfully saved sidecar ref, not permission to perform a mutation."""
    reference: tuple[str, str]


# A decoded baseline is admitted only by the private async start path after
# rechecking its detached source and scope; clients cannot supply this token.
_ASYNC_BASELINE_TOKEN = object()


class RegistryReceiptChain:
    """One live writer; reopened views only read immutable accepted evidence.

start() must run before any effect. prepared_digests is trusted backend metadata
for the ORIGINAL immutable preparations, not a client-selected resolver. All
steps are plain registry/helpers followed by at most one aggregate YAML step.
Listeners, interleaved YAML and unknown predecessors remain unsupported.
"""

    def __init__(self, store: RegistryReceiptStore, operation_id: str, plan: Plan,
                 receipt: ValidationReceipt, prepared_digests: dict[str, str], *, yaml_original_metadata=None,
                 dashboard_original_metadata=None, _async_baseline=None):
        from .native_template_state_yaml import PreparedTemplateStateYAML, PreparedMixedTemplateStateYAML, PreparedMixedPowercalcYAML, assert_state_yaml_composition
        from .native_external_yaml import PreparedExternalStateYAML
        if (type(store) is not RegistryReceiptStore or type(plan) is not Plan
                or type(operation_id) is not str or not operation_id):
            _fail('binding_invalid')
        plan.validate()
        if not plan.native_inputs:
            _fail('gap_original_native_inputs')
        yaml_steps = [i for i, step in enumerate(plan.steps) if step.adapter == 'yaml']
        if yaml_steps and yaml_steps != [len(plan.steps) - 1]:
            _fail('gap_yaml_order')
        for step in plan.steps:
            if step.caused_by:
                _fail('gap_native_listeners')
            if step.adapter not in ('registry', 'helpers', 'yaml', 'energy', 'dashboard'):
                _fail({'helper': 'gap_config_entry_mapping', 'yaml': 'gap_yaml_predecessor',
                       'dashboard': 'gap_nonnative_predecessor',
                       'energy': 'gap_nonnative_predecessor'}.get(step.adapter, 'gap_unknown_predecessor'))
        self.store, self.preparations = store, store.preparations
        self.operation_id, self.plan = operation_id, plan
        if _async_baseline is None:
            self.baseline = self.preparations.resolve_native_inputs(plan.native_inputs, receipt)
        else:
            from .native_input_baseline import NativeInputBaseline
            if (type(_async_baseline) is not tuple or len(_async_baseline) != 2
                    or _async_baseline[0] is not _ASYNC_BASELINE_TOKEN
                    or type(_async_baseline[1]) is not NativeInputBaseline):
                _fail('native_input_preparation_rejected')
            self.baseline = _async_baseline[1]
        self.version = receipt.version
        self.root_id = _event_id(['root', operation_id, plan.fingerprint])
        self.original_receipt = receipt
        self.yaml_index = yaml_steps[0] if yaml_steps else None
        self.changes, bindings = [], []
        self._yaml_evidence = None
        self._helper_origins = {}  # Immutable target-row bytes, never current IO.
        original_config = None
        if (type(prepared_digests) is not dict
                or set(prepared_digests) != {s.prepared_ref for s in plan.steps}):
            _fail('preparation_binding_invalid')
        for step in plan.steps:
            digest = prepared_digests[step.prepared_ref]
            original_payload = self.preparations.resolve(step.prepared_ref, digest)
            if step.adapter in ('helpers', 'yaml') and _digest(original_payload) != digest:
                _fail('preparation_binding_invalid')
            change = decode_change(original_payload)
            from .energy_native import PreparedEnergy
            from .lovelace_native import PreparedDashboard
            expected_type = {'helpers': PreparedHelper, 'yaml': PreparedYAML,
                             'registry': PreparedRegistryChange, 'energy': PreparedEnergy,
                             'dashboard': PreparedDashboard}[step.adapter]
            if (type(change) is not expected_type
                    and not (step.adapter == 'helpers' and type(change) is PreparedPowercalcGroupMetadata)
                    and not (step.adapter == 'yaml' and (type(change) in (PreparedTemplateStateYAML, PreparedMixedTemplateStateYAML, PreparedExternalStateYAML)
                                                        or _is_powercalc_yaml(change)))):
                _fail('preparation_mismatch')
            if step.adapter == 'dashboard':
                if (step.identity != change.before.dashboard.identity
                        or change.before.revision != step.before_revision
                        or change.after_revision != step.after_revision):
                    _fail('preparation_mismatch')
            elif step.adapter == 'energy':
                if (step.identity != 'energy' or change.before.revision != step.before_revision
                        or change.after_revision != step.after_revision):
                    _fail('preparation_mismatch')
            elif (change.identity != step.identity
                    or change.before_revision != step.before_revision
                    or change.after_revision != step.after_revision):
                _fail('preparation_mismatch')
            if step.adapter == 'registry':
                if type(change) is not PreparedRegistryChange or change.kind not in ('entity', 'device'):
                    _fail('preparation_mismatch')
                binding = {'ref': step.prepared_ref, 'digest': digest,
                           'registry_digest': prepared_registry_digest(change)}
            elif step.adapter == 'energy':
                from .powercalc_energy_receipts import validate_prepared_energy
                validate_prepared_energy(self, change)
                binding = {'ref': step.prepared_ref, 'digest': digest,
                           'energy_digest': _digest(json.loads(_json(asdict(change))))}
            elif step.adapter == 'dashboard':
                from .dashboard_receipts import validate_prepared
                validate_prepared(self, change)
                binding = {'ref': step.prepared_ref, 'digest': digest,
                           'dashboard_digest': _digest(json.loads(_json(asdict(change))))}
            elif step.adapter == 'yaml':
                change.checked()
                if type(change) in (PreparedTemplateStateYAML, PreparedMixedTemplateStateYAML, PreparedMixedPowercalcYAML, PreparedExternalStateYAML):
                    assert_state_yaml_composition(self, change)
                if _is_powercalc_yaml(change):
                    _assert_powercalc_yaml(self, change)
                if change.receipt != receipt:
                    _fail('yaml_original_receipt_mismatch')
                binding = {'ref': step.prepared_ref, 'digest': digest,
                           'yaml_digest': _digest(json.loads(_json(asdict(change))))}
            else:
                if type(change) not in (PreparedHelper, PreparedPowercalcGroupMetadata):
                    _fail('preparation_mismatch')
                entry_id = change.before['identity']['entry_id']
                if original_config is None:
                    original_config = _loads(next(item.raw for item in self.baseline.files
                        if item.key == 'core.config_entries'))
                rows, index = self._row(original_config, 'config', entry_id)
                if _json(_config_projection(rows[index])) != _json(change.before):
                    _fail('preparation_source_mismatch')
                self._helper_origins[len(self.changes)] = _json(rows[index])
                binding = {'ref': step.prepared_ref, 'digest': digest,
                           'helper_digest': prepared_helper_digest(change),
                           'entry_id': entry_id, 'baseline_row_digest': _sha(_json(rows[index]))}
            if step.adapter == 'yaml':
                # Private detached copy of the fully validated original, never live IO.
                self._yaml_evidence = (_freeze_json(original_payload), _freeze_json(binding), deepcopy(change))
            self.changes.append(change)
            bindings.append(binding)
        for change in self.changes:
            if type(change) is PreparedPowercalcGroupMetadata:
                assert_original_group(self, change)
        if sum(step.adapter == 'energy' for step in plan.steps) > 1:
            _fail('energy_step_duplicate')
        self.root = {'kind': 'registry_chain', 'schema': 1,
                     'operation_id': operation_id, 'fingerprint': plan.fingerprint,
                     'native_inputs': list(plan.native_inputs), 'bindings': bindings}
        if self.yaml_index is not None:
            # start requires original-fenced metadata; reopen reads its immutable root.
            if yaml_original_metadata is None:
                saved = store.read(self.root_id)
                if saved is None:
                    _fail('yaml_original_metadata_required')
                yaml_original_metadata = saved['payload'].get('yaml_original_metadata')
            from .accepted_input_state import validate_yaml_metadata
            metadata = validate_yaml_metadata(receipt, self.changes[self.yaml_index],
                                              yaml_original_metadata)
            self.root.update(schema=2, original_receipt_sha256=_sha(self.baseline.receipt_json),
                             yaml_original_metadata=metadata)
        dashboard_changes = [change for step, change in zip(plan.steps, self.changes, strict=True)
                             if step.adapter == 'dashboard']
        if dashboard_changes:
            if self.yaml_index is None:
                self.root.update(schema=2, original_receipt_sha256=_sha(self.baseline.receipt_json))
            if dashboard_original_metadata is None:
                saved = store.read(self.root_id)
                if saved is None:
                    _fail('dashboard_original_metadata_required')
                dashboard_original_metadata = saved['payload'].get('dashboard_original_metadata')
            from .dashboard_receipts import validate_original_metadata
            self.root['dashboard_original_metadata'] = validate_original_metadata(
                receipt, dashboard_changes, dashboard_original_metadata)
        self.root_digest = _digest(self.root)
        self.writable = False
        self.active = None
        self._cache = None  # Derived only from acknowledged immutable durable refs.
        self._cache_rows_check = None
        self._cold_projection = None  # Read-only qualified metadata until inverse admission.
        self._effective_cold = None
        self._setup_history = []
        self._setup_positions = {}
        self._powercalc_preparation_snapshot = None
        if self.yaml_index is not None and _is_powercalc_yaml(self.changes[self.yaml_index]):
            # The constructor has already performed every semantic check on
            # this exact ORIGINAL and all referenced preparations. Preserve
            # a fully typed, signed-zero-sensitive immutable proof per chain;
            # this is not a cache of native files, managers or runtime state.
            refs = tuple(dict.fromkeys((plan.native_inputs[0], *(step.prepared_ref for step in plan.steps))))
            self._powercalc_preparation_snapshot = tuple(
                (ref, _freeze_json(self.preparations.plans[ref])) for ref in refs)
            self._powercalc_original_objects = (self.plan, self.original_receipt, self.baseline)

        self._dashboard_preparation_snapshot = None
        if dashboard_changes:
            from .native_template_yaml_server import _baseline_stamp
            refs = tuple(dict.fromkeys((plan.native_inputs[0], *(step.prepared_ref for step in plan.steps))))
            self._dashboard_preparation_snapshot = (
                tuple((ref, _freeze_json(self.preparations.plans[ref])) for ref in refs),
                _freeze_json(asdict(plan)), _freeze_json(asdict(receipt)),
                _baseline_stamp(self.baseline), _freeze_json(self.root['bindings']))

    def _dashboard_preparations_unchanged(self, index):
        """Reuse semantic validation only while every ORIGINAL input is intact."""
        saved = self._dashboard_preparation_snapshot
        if saved is None:
            return False
        from .native_template_yaml_server import _baseline_stamp
        self.preparations._ready()
        rows, plan, receipt, baseline, bindings = saved
        if (not _exact_json_equal(asdict(self.plan), plan)
                or not _exact_json_equal(asdict(self.original_receipt), receipt)
                or _baseline_stamp(self.baseline) != baseline
                or not _exact_json_equal(self.root['bindings'], bindings)
                or any(not _exact_json_equal(self.preparations.plans.get(ref), row)
                       for ref, row in rows)):
            _fail('dashboard_original_preparation_changed')
        return True

    def _powercalc_preparations_unchanged(self):
        saved = self._powercalc_preparation_snapshot
        if saved is None:
            return False
        self.preparations._ready()
        if (self.plan is not self._powercalc_original_objects[0]
                or self.original_receipt is not self._powercalc_original_objects[1]
                or self.baseline is not self._powercalc_original_objects[2]
                or any(not _exact_json_equal(self.preparations.plans.get(ref), row)
                       for ref, row in saved)):
            _fail('powercalc_original_preparation_changed')
        return True

    @classmethod
    async def start(cls, store: RegistryReceiptStore, operation_id: str, plan: Plan,
                    receipt: ValidationReceipt, prepared_digests: dict[str, str], *,
                    yaml_original_metadata=None, dashboard_original_metadata=None,
                    hass=None, guard=None) -> RegistryReceiptChain:
        from .native_template_state_yaml import PreparedTemplateStateYAML, PreparedMixedTemplateStateYAML
        from .native_external_yaml import PreparedExternalStateYAML
        yaml_indices = [i for i, step in enumerate(plan.steps) if step.adapter == 'yaml']
        if yaml_indices and yaml_indices != [len(plan.steps) - 1]:
            _fail('gap_yaml_order')
        yaml_steps = [plan.steps[i] for i in yaml_indices]
        if yaml_steps:
            from .accepted_input_state import capture_yaml_original_metadata
            step = yaml_steps[-1]
            change = decode_change(store.preparations.resolve(
                step.prepared_ref, prepared_digests[step.prepared_ref]))
            if (type(change) not in (PreparedYAML, PreparedTemplateStateYAML, PreparedMixedTemplateStateYAML, PreparedExternalStateYAML)
                    and not _is_powercalc_yaml(change)):
                _fail('preparation_mismatch')
            captured = capture_yaml_original_metadata(receipt, change)
            if yaml_original_metadata is not None and canonical(yaml_original_metadata)[0] != captured:
                _fail('yaml_original_metadata_mismatch')
            yaml_original_metadata = captured
        dashboard_steps = [step for step in plan.steps if step.adapter == 'dashboard']
        if dashboard_steps:
            from .dashboard_receipts import capture_original_metadata
            changes = [decode_change(store.preparations.resolve(step.prepared_ref,
                       prepared_digests[step.prepared_ref])) for step in dashboard_steps]
            captured = capture_original_metadata(receipt, changes)
            if dashboard_original_metadata is not None and canonical(dashboard_original_metadata)[0] != captured:
                _fail('dashboard_original_metadata_mismatch')
            dashboard_original_metadata = captured
        if hass is None:
            obj = cls(store, operation_id, plan, receipt, prepared_digests,
                      yaml_original_metadata=yaml_original_metadata,
                      dashboard_original_metadata=dashboard_original_metadata)
            obj._initial()
            await store.create(obj.root_id, obj.root)
        else:
            from .native_input_baseline import _drained, _receipt_bytes, pinned_original_inputs
            if not callable(guard):
                _fail('binding_invalid')
            def check_guard():
                result = guard()
                if inspect.isawaitable(result):
                    if inspect.iscoroutine(result):
                        result.close()
                    _fail('synchronous_guard_required')
                if result is not None and result is not True:
                    _fail('guard_rejected')
            check_guard()
            reference = plan.native_inputs
            receipt_bytes = _receipt_bytes(receipt)
            plan_snapshot = _freeze_json(asdict(plan))
            digests_snapshot = _freeze_json(prepared_digests)
            detached = store.preparations.resolve(reference[0], reference[1])
            detached_receipt = deepcopy(receipt)
            def decode_detached():
                isolated = PreparedStore(None)
                isolated.plans = {reference[0]: {'digest': reference[1], 'payload': detached}}
                return isolated.resolve_native_inputs(reference, detached_receipt)
            def check_admission():
                check_guard()
                current = store.preparations.resolve(reference[0], reference[1])
                if (canonical_digest(current) != reference[1]
                        or not _exact_json_equal(asdict(plan), plan_snapshot)
                        or not _exact_json_equal(prepared_digests, digests_snapshot)
                        or _receipt_bytes(receipt) != receipt_bytes):
                    _fail('native_input_preparation_changed')
            async with pinned_original_inputs(hass, receipt, guard=check_guard) as (observed, verify):
                baseline = await _drained(hass.async_add_executor_job, decode_detached)
                if observed != baseline:
                    _fail('native_input_preparation_changed')
                check_admission()
                obj = cls(store, operation_id, plan, receipt, prepared_digests,
                          yaml_original_metadata=yaml_original_metadata,
                          dashboard_original_metadata=dashboard_original_metadata,
                          _async_baseline=(_ASYNC_BASELINE_TOKEN, baseline))
                obj._initial()
                check_admission()
                await store.create(obj.root_id, obj.root, guard=check_admission, async_guard=verify)
        obj.writable = True
        return obj

    @classmethod
    def reopen(cls, store: RegistryReceiptStore, operation_id: str, plan: Plan,
               receipt: ValidationReceipt, prepared_digests: dict[str, str]) -> RegistryReceiptChain:
        obj = cls(store, operation_id, plan, receipt, prepared_digests)
        row = store.read(obj.root_id)
        if row != {'digest': obj.root_digest, 'payload': obj.root}:
            _fail('root_binding_mismatch')
        obj._reconstruct()  # Includes pending intent detection and graph checks.
        return obj

    @classmethod
    async def async_bind_template_reverse(cls, hass, operation_id, fingerprint, *,
                                          activation_lease, guard, refresh, expected_head=None):
        """Installed admission; never upgrades this class's readonly reopen.

        Returns a scoped reverse session, with actual freshly loaded durable
        stores and native proofs. No caller-provided evidence/proof callbacks.
        """
        if cls is not RegistryReceiptChain:
            _fail('installed_binding_required')
        from .native_template_reverse import NativeTemplateReverse
        return await NativeTemplateReverse.bind(hass, operation_id, fingerprint,
            activation_lease=activation_lease, guard=guard, refresh=refresh,
            expected_head=expected_head)

    def _context(self, context):
        if (type(context) is not PhaseContext
                or context.record.operation_id != self.operation_id
                or context.record.plan != self.plan):
            _fail('phase_binding_mismatch')
        direction = context.record.direction
        context.require_effect(context.step, direction)
        if context.record.status != ('applying' if direction == 'forward' else 'rolling_back'):
            _fail('phase_status_mismatch')
        binding = self.root['bindings'][context.index]
        result = {'index': context.index, 'key': context.step.key,
                  'identity': context.step.identity, 'prepared_ref': context.step.prepared_ref,
                  'prepared_digest': binding['digest'],
                  'direction': direction, 'phases': list(context.record.phases),
                  'status': context.record.status}
        name = {'helpers': 'helper_digest', 'yaml': 'yaml_digest',
                'registry': 'registry_digest', 'energy': 'energy_digest',
                'dashboard': 'dashboard_digest'}[context.step.adapter]
        result[name] = binding[name]
        prefix_key = _event_id(['controlled_pc_prefix_store_inverse', self.root_id, 'receipt'])
        prefix_reverse = direction == 'rollback' and self.store.read(prefix_key) is not None
        if direction == 'rollback' and (self._script_reverse_order() is not None or prefix_reverse):
            if context.record.restore_attempted is not True:
                _fail('reverse_admission_required')
            result['restore_attempted'] = True
        return result

    def _original_change(self, index):
        """Re-resolve immutable original; never validate mutable cached helpers."""
        from .native_template_state_yaml import PreparedTemplateStateYAML, PreparedMixedTemplateStateYAML, PreparedMixedPowercalcYAML, assert_state_yaml_composition
        from .native_external_yaml import PreparedExternalStateYAML
        if self.plan.steps[index].adapter == 'yaml':
            binding = self.root['bindings'][index]
            payload = self.preparations.resolve(binding['ref'], binding['digest'])
            original_payload, original_binding, original_change = self._yaml_evidence
            # Resolve on every call, then compare EVERY stored node and its type
            # to the original validated tree. No mutable input or physical fence
            # is cached. Return a detached original, not a mutable caller object.
            if (not _exact_json_equal(binding, original_binding)
                    or not _exact_json_equal(payload, original_payload)
                    or self.changes[index] != original_change):
                _fail('preparation_mismatch')
            change = deepcopy(original_change)
            if type(change) in (PreparedTemplateStateYAML, PreparedMixedTemplateStateYAML, PreparedMixedPowercalcYAML, PreparedExternalStateYAML):
                assert_state_yaml_composition(self, change)
            if _is_powercalc_yaml(change) and not self._powercalc_preparations_unchanged():
                _assert_powercalc_yaml(self, change)
            return change
        if self.plan.steps[index].adapter == 'dashboard':
            from .lovelace_native import PreparedDashboard
            from .dashboard_receipts import validate_prepared
            binding = self.root['bindings'][index]
            payload = self.preparations.resolve(binding['ref'], binding['digest'])
            change = decode_change(payload)
            if (_digest(payload) != binding['digest'] or type(change) is not PreparedDashboard
                    or _digest(json.loads(_json(asdict(change)))) != binding['dashboard_digest']
                    or change != self.changes[index]):
                _fail('dashboard_preparation_mismatch')
            if not self._dashboard_preparations_unchanged(index):
                validate_prepared(self, change)
            return change
        if self.plan.steps[index].adapter == 'energy':
            from .energy_native import PreparedEnergy
            binding = self.root['bindings'][index]
            payload = self.preparations.resolve(binding['ref'], binding['digest'])
            change = decode_change(payload)
            if (_digest(payload) != binding['digest'] or type(change) is not PreparedEnergy
                    or _digest(json.loads(_json(asdict(change)))) != binding['energy_digest']
                    or change != self.changes[index]):
                _fail('energy_preparation_mismatch')
            if not self._powercalc_preparations_unchanged():
                from .powercalc_energy_receipts import validate_prepared_energy
                validate_prepared_energy(self, change)
            return change
        if self.plan.steps[index].adapter != 'helpers':
            binding = self.root['bindings'][index]
            payload = self.preparations.resolve(binding['ref'], binding['digest'])
            change = decode_change(payload)
            if (_digest(payload) != binding['digest']
                    or type(change) is not PreparedRegistryChange
                    or prepared_registry_digest(change) != binding['registry_digest']
                    or change != self.changes[index]):
                _fail('preparation_mismatch')
            return change
        binding = self.root['bindings'][index]
        payload = self.preparations.resolve(binding['ref'], binding['digest'])
        if _digest(payload) != binding['digest']:
            _fail('preparation_binding_invalid')
        change = decode_change(payload)
        step = self.plan.steps[index]
        if (type(change) not in (PreparedHelper, PreparedPowercalcGroupMetadata)
                or prepared_helper_digest(change) != binding['helper_digest']
                or change.before['identity']['entry_id'] != binding['entry_id']
                or (change.identity, change.before_revision, change.after_revision)
                   != (step.identity, step.before_revision, step.after_revision)):
            _fail('preparation_mismatch')
        # Revalidate the original target, not every multi-MiB baseline document
        # once per helper per source check. No source is derived from current.
        origin = self._helper_origins[index]
        if (_sha(origin) != binding['baseline_row_digest']
                or _json(_config_projection(_loads(origin))) != _json(change.before)):
            _fail('preparation_source_mismatch')
        return change

    def _slot(self, kind, index, direction):
        return _event_id([self.root_id, kind, index, direction])

    def _initial(self):
        states = {}
        for item in self.baseline.files:
            if item.raw is None:
                _fail('gap_absent_native_file')
            states[item.key] = {'document': _loads(item.raw), 'sha256': item.sha256,
                                'identity': list(item.identity)}
        return states

    @staticmethod
    def _row(document, kind, identity):
        plural = {'entity': 'entities', 'device': 'devices', 'config': 'entries'}[kind]
        identity_key = 'entry_id' if kind == 'config' else 'id'
        rows = document['data'][plural]
        indices = [i for i, row in enumerate(rows) if row.get(identity_key) == identity]
        if len(indices) != 1:
            _fail('identity_mismatch')
        return rows, indices[0]

    def _summary(self, states):
        return {key: {'sha256': state['sha256'], 'identity': state['identity'],
                      'document_sha256': _sha(_json(state['document']))}
                for key, state in states.items()}

    def _foreign_device_eligible(self):
        """Qualify standalone registry and a narrow, sealed state-only Template."""
        reference = self.plan.native_inputs
        row = self.preparations.plans.get(reference[0]) if reference else None
        payload = row.get('payload') if type(row) is dict else None
        standalone = (self.version == '2026.11.1'
                and set(self.plan.required_scopes) == {'registry'}
                and set(self.plan.verification_adapters) == {'registry'}
                and all(step.adapter == 'registry' for step in self.plan.steps)
                and type(payload) is dict and payload.get('composition') is None)
        if standalone:
            return True
        if (self.version != '2026.11.1'
                or self.plan.required_scopes != ('registry', 'yaml')
                or self.plan.covered_scopes != self.plan.required_scopes
                or self.plan.verification_adapters != self.plan.required_scopes
                or tuple(step.adapter for step in self.plan.steps) != ('registry', 'yaml')
                or len(self.changes) != 2 or self.changes[0].kind != 'entity'):
            return False
        try:
            from .native_template_state_composition import TemplateStateComposition
            from jinja2 import Environment, nodes
            _, composition = self.preparations.resolve_composition(reference)
            if (type(composition) is not TemplateStateComposition
                    or composition.evidence.ledger.definitions
                    or composition.evidence.ledger.findings
                    or composition.physical_consumers):
                return False
            allowed = (nodes.Template, nodes.Output, nodes.TemplateData, nodes.Const,
                       nodes.Call, nodes.Name, nodes.Filter, nodes.Mul)
            for source in (composition.state_config_program.original_json,
                           composition.state_config_program.candidate_json):
                value = json.loads(source)
                pending = [value]
                while pending:
                    item = pending.pop()
                    if type(item) is list:
                        pending.extend(item)
                    elif type(item) is dict:
                        if set(item) == {'$template'}:
                            tree = Environment().parse(item['$template'])
                            for node in tree.find_all(nodes.Node):
                                if type(node) not in allowed:
                                    return False
                                if type(node) is nodes.Name and node.name != 'states':
                                    return False
                                if type(node) is nodes.Call and (type(node.node) is not nodes.Name
                                        or node.node.name != 'states' or len(node.args) != 1
                                        or type(node.args[0]) is not nodes.Const
                                        or type(node.args[0].value) is not str
                                        or node.kwargs or node.dyn_args or node.dyn_kwargs):
                                    return False
                                if type(node) is nodes.Filter and (node.name != 'int'
                                        or node.kwargs or node.dyn_args or node.dyn_kwargs
                                        or any(type(arg) is not nodes.Const for arg in node.args)):
                                    return False
                        else:
                            pending.extend(item.values())
            return True
        except (ValueError, TypeError, KeyError, AttributeError):
            return False

    def _foreign_device_advance(self, states, payload, head, sequence, *, owned=None):
        """Replay a single pre-intent, independently observed device image."""
        from .native_input_baseline import _envelope
        from .native_discovery_inputs import DiscoveryNativeFile, DiscoveryNativeInputs
        from .review_device_settle import _unrelated_device_change
        from .transaction import Refused
        if (not self._foreign_device_eligible()
                or set(payload) != {'kind', 'schema', 'chain', 'operation_id', 'fingerprint',
                                    'source_chain', 'sequence', 'source', 'raw', 'identity'}
                or payload['kind'] != 'foreign_device_delta' or payload['schema'] != 1
                or type(payload['schema']) is not int or payload['chain'] != self.root_id
                or payload['operation_id'] != self.operation_id
                or payload['fingerprint'] != self.plan.fingerprint
                or payload['source_chain'] != head or payload['sequence'] != sequence
                or type(payload['sequence']) is not int or payload['source'] != self._summary(states)):
            _fail('foreign_device_binding_mismatch')
        try:
            raw = base64.b64decode(payload['raw'], validate=True)
            if base64.b64encode(raw).decode('ascii') != payload['raw']:
                _fail('foreign_device_encoding_invalid')
            document = _envelope(raw, KEYS[1], self.version)
        except (ValueError, TypeError):
            _fail('foreign_device_encoding_invalid')
        identity = payload['identity']
        old = states[KEYS[1]]
        if (type(identity) is not list or len(identity) != 3
                or any(type(value) is not int or value < 0 for value in identity)
                or identity[1] == 0 or not stat.S_ISREG(identity[2])
                or identity[0] != old['identity'][0] or identity[2] != old['identity'][2]):
            _fail('file_identity_invalid')
        # Child rows never change in this scope. Device removal in Core 11.1
        # appends a tombstone; preserve every existing tombstone and verify the
        # exact native projection of each newly removed device below.
        comparison = document
        if owned is not None:
            if type(owned) is not NativeRegistryMutation or owned.kind != 'device':
                _fail('foreign_device_scope_invalid')
            # Semantic comparison only; the raw observation and identity remain
            # the real native image throughout persistence and reconstruction.
            comparison = deepcopy(document)
            before_rows, before_index = self._row(old['document'], 'device', owned.identity)
            rows, index = self._row(comparison, 'device', owned.identity)
            if (_json(before_rows[before_index]) != _json(_loads(owned.before_json.encode()))
                    or _json(rows[index]) != _json(_loads(owned.after_json.encode()))):
                _fail('mutation_observation_mismatch')
            rows[index] = deepcopy(before_rows[before_index])
        before_data, after_data = old['document']['data'], comparison['data']
        if _json(before_data['child_devices']) != _json(after_data['child_devices']):
            _fail('foreign_device_scope_invalid')
        old_deleted, new_deleted = before_data['deleted_devices'], after_data['deleted_devices']
        if _json(new_deleted[:len(old_deleted)]) != _json(old_deleted):
            _fail('foreign_device_scope_invalid')
        old_devices = {row.get('id'): row for row in before_data['devices']}
        new_ids = {row.get('id') for row in after_data['devices']}
        removed = old_devices.keys() - new_ids
        tombstones = new_deleted[len(old_deleted):]
        if (len(tombstones) != len(removed)
                or {row.get('id') for row in tombstones} != removed):
            _fail('foreign_device_scope_invalid')
        config_rows = states[KEYS[2]]['document']['data']['entries']
        copied = ('area_id', 'config_entry_id', 'config_subentry_id', 'connections',
                  'created_at', 'disabled_by', 'identifiers',
                  'id', 'labels', 'name_by_user')
        for tombstone in tombstones:
            source = old_devices[tombstone['id']]
            config = [row for row in config_rows if row.get('entry_id') == source.get('config_entry_id')]
            if (len(config) > 1 or set(tombstone) != set(copied) | {'disabled_by_undefined', 'modified_at', 'orphaned_timestamp', 'domain'}
                    or any(_json(tombstone.get(key)) != _json(source.get(key)) for key in copied)
                    or tombstone['disabled_by_undefined'] is not False
                    or tombstone['orphaned_timestamp'] is not None
                    or tombstone['domain'] != (config[0].get('domain') if config else None)
                    or type(tombstone['modified_at']) is not str or not tombstone['modified_at']):
                _fail('foreign_device_scope_invalid')
        protected = {change.identity for change in self.changes if change.kind == 'device'}
        entity_data = states[KEYS[0]]['document']['data']
        for collection in ('entities', 'deleted_entities'):
            for row in entity_data[collection]:
                device_id = row.get('device_id')
                if device_id is not None:
                    if type(device_id) is not str or not device_id:
                        _fail('foreign_device_scope_invalid')
                    protected.add(device_id)
        def image(current):
            files = []
            for key in KEYS:
                entry = current[key]
                files.append(DiscoveryNativeFile(key, b'', tuple(entry['identity']), 0, 0,
                                                 _json(entry['document']['data'])))
            return DiscoveryNativeInputs(self.version, self.original_receipt.config_root, tuple(files))
        updated = deepcopy(states)
        updated[KEYS[1]] = {'document': document, 'sha256': _sha(raw), 'identity': identity}
        comparison_states = deepcopy(updated)
        comparison_states[KEYS[1]]['document'] = comparison
        try:
            unrelated = _unrelated_device_change(image(states), image(comparison_states), set(), protected)
        except (Refused, KeyError, TypeError, ValueError):
            _fail('foreign_device_scope_invalid')
        if not unrelated:
            _fail('foreign_device_scope_invalid')
        if self.plan.required_scopes == ('registry', 'yaml'):
            # Only one native name update, with no membership, topology or
            # other metadata changes, is qualified for this composition.
            new_devices = {row.get('id'): row for row in after_data['devices']}
            changed = {key for key in old_devices.keys() | new_devices.keys()
                       if _json(old_devices.get(key)) != _json(new_devices.get(key))}
            if len(changed) != 1 or old_devices.keys() != new_devices.keys() or tombstones:
                _fail('foreign_device_scope_invalid')
            device_id = next(iter(changed))
            before, after = old_devices[device_id], new_devices[device_id]
            if (any(_json(before.get(key)) != _json(after.get(key))
                    for key in (before.keys() | after.keys()) - {'name', 'modified_at'})
                    or before.get('name') == after.get('name')):
                _fail('foreign_device_scope_invalid')
            _, composition = self.preparations.resolve_composition(self.plan.native_inputs)
            if any(device_id in source.decode('utf-8') for source in
                   (composition.state_config_program.original_json,
                    composition.state_config_program.candidate_json)):
                _fail('foreign_device_scope_invalid')
        return updated

    def _device_has_foreign_rows(self, states, result_states, mutation):
        source = states[KEYS[1]]['document']
        projected = deepcopy(result_states[KEYS[1]]['document'])
        source_rows, source_index = self._row(source, 'device', mutation.identity)
        rows, index = self._row(projected, 'device', mutation.identity)
        if (_json(source_rows[source_index]) != _json(_loads(mutation.before_json.encode()))
                or _json(rows[index]) != _json(_loads(mutation.after_json.encode()))):
            _fail('mutation_observation_mismatch')
        rows[index] = deepcopy(source_rows[source_index])
        return _json(source) != _json(projected)

    async def accept_foreign_device_before_first_intent(self, hass, *, guard, context=None):
        """Record one independently observed delta; registry-only Core 11.1.

        The native observer pins disk and checks the live managers and original
        non-native sources. The caller retains its coordinator/editor lease.
        No pending or completed effect is eligible for this first increment.
        """
        from .native_input_observation import NativeInputObservation, async_observe_native_inputs
        if (not self.writable or self.active is not None or not callable(guard)
                or not self._foreign_device_eligible()):
            _fail('foreign_device_scope_invalid')
        states, head, sequence, completed, pending = self._reconstruct()
        if pending is not None:
            _fail('foreign_device_scope_invalid')
        if sequence != 0:
            if context is None:
                _fail('foreign_device_scope_invalid')
            self._context(context)
            self._phase_state(context, completed)
        elif completed or head != self.root_digest:
            _fail('foreign_device_scope_invalid')
        observed = await async_observe_native_inputs(hass, self.original_receipt, guard=guard)
        guard()
        if (type(observed) is not NativeInputObservation
                or observed.original_receipt_json != self.baseline.receipt_json
                or observed.version != self.version):
            _fail('foreign_device_observation_invalid')
        rows = tuple(RegistryRawObservation(item.key, item.raw, item.identity) for item in observed.files)
        if len(rows) != 3 or tuple(item.key for item in rows) != KEYS:
            _fail('observations_invalid')
        for index in (0, 2):
            expected = states[KEYS[index]]
            item = rows[index]
            if (list(item.identity) != expected['identity'] or _sha(item.raw) != expected['sha256']
                    or _json(_loads(item.raw)) != _json(expected['document'])):
                _fail('source_observation_mismatch')
        device = rows[1]
        if (list(device.identity) == states[KEYS[1]]['identity']
                and _sha(device.raw) == states[KEYS[1]]['sha256']):
            self._observe(rows, states)
            return False
        payload = {'kind': 'foreign_device_delta', 'schema': 1, 'chain': self.root_id,
                   'operation_id': self.operation_id, 'fingerprint': self.plan.fingerprint,
                   'source_chain': head, 'sequence': sequence, 'source': self._summary(states),
                   'raw': base64.b64encode(device.raw).decode('ascii'),
                   'identity': list(device.identity)}
        self._foreign_device_advance(states, payload, head, sequence)
        guard()
        await self.store.create(_event_id(['foreign_device_delta', self.root_id, head]), payload,
                                guard=guard)
        return True

    def _advance(self, states, payload, change):
        """Replay an already accepted immutable delta, never a fresh image."""
        from .powercalc_source_receipts import _composition
        from .controlled_powercalc_composition import ControlledPowercalcComposition
        composition = _composition(self)
        if type(composition) is ControlledPowercalcComposition:
            from .controlled_powercalc_setup_receipts import validate_registry_handoff
            validate_registry_handoff(self, payload.get('controlled_powercalc_handoff'), payload['binding'])
        elif payload.get('controlled_powercalc_handoff') is not None:
            _fail('foreign_controlled_powercalc_handoff')
        from .native_helper_placeholder_receipts import validate_placeholder_receipt
        validate_placeholder_receipt(self, payload, change)
        from .powercalc_group_receipts import validate_group_receipt
        validate_group_receipt(self, payload, change)
        from .powercalc_source_receipts import validate_source_receipt
        validate_source_receipt(self, payload, change)
        if type(change) in (PreparedHelper, PreparedPowercalcGroupMetadata):
            return self._advance_config(states, payload, change)
        foreign = payload.get('foreign_device_delta')
        same_store = foreign is not None and change.kind == 'device'
        if foreign is not None:
            if (change.kind not in ('entity', 'device')
                    or (change.kind == 'entity' and payload.get('binding', {}).get('direction') != 'forward')
                    or not self._foreign_device_eligible()):
                _fail('foreign_device_scope_invalid')
            foreign_states = self._foreign_device_advance(states, foreign, payload['source_chain'],
                payload['sequence'], owned=NativeRegistryMutation(**payload['mutation']) if same_store else None)
            if not same_store:
                states = foreign_states
        key = 'core.' + change.kind + '_registry'
        semantic = deepcopy(states)
        rows, index = self._row(semantic[key]['document'], change.kind, change.identity)
        if payload['source_index'] != index or type(payload['source_index']) is not int:
            _fail('native_order_mismatch')
        stamp = payload['mutation']
        if (stamp['kind'], stamp['identity']) != (change.kind, change.identity):
            _fail('mutation_binding_mismatch')
        before, after = _loads(stamp['before_json'].encode()), _loads(stamp['after_json'].encode())
        if _json(rows[index]) != _json(before) or after.get('id') != change.identity:
            _fail('mutation_source_mismatch')
        rows[index] = after
        if change.kind == 'entity' and before['entity_id'] != after['entity_id']:
            rows.append(rows.pop(index))
        result = foreign_states if same_store else semantic
        result_rows, actual_index = self._row(result[key]['document'], change.kind, change.identity)
        if (_json(result_rows[actual_index]) != _json(after)
                or payload['result_index'] != actual_index or type(payload['result_index']) is not int):
            _fail('native_order_mismatch')
        observed = payload['result']
        audit = payload['audit']
        binding = payload['binding']
        if audit != asdict(NativeRegistryEffectAudit(
                change.kind, change.identity,
                'forward' if binding['direction'] == 'forward' else 'reverse',
                states[key]['sha256'], observed[key]['sha256'],
                prepared_registry_digest(change), before.get('modified_at'), after.get('modified_at'))):
            _fail('audit_binding_mismatch')
        # Reopening must enforce the same semantic preparation boundary as the
        # live writer. Stored hashes alone cannot replace that check. These
        # canonical bytes validate reconstructed content only; actual physical
        # raw hashes above remain independently bound and checked by _observe.
        source_content = _json(states[key]['document'])
        result_content = _json(semantic[key]['document'])
        content_audit = NativeRegistryEffectAudit(change.kind, change.identity,
            'forward' if binding['direction'] == 'forward' else 'reverse',
            _sha(source_content), _sha(result_content), prepared_registry_digest(change),
            before.get('modified_at'), after.get('modified_at'))
        validate_registry_transition(source_content, result_content, change,
            version=self.version, direction=content_audit.direction,
            native_effect_audit=content_audit,
            powercalc_group_effect=(payload.get('powercalc_group_own_id') is not None
                                    or payload.get('controlled_powercalc_group') is not None))
        source_summary = self._summary(states)
        for item_key in KEYS:
            identity = observed[item_key]['identity']
            if (type(identity) is not list or len(identity) != 3
                    or any(type(value) is not int or value < 0 for value in identity)
                    or identity[1] == 0 or not stat.S_ISREG(identity[2])
                    or identity[0] != states[item_key]['identity'][0]
                    or identity[2] != states[item_key]['identity'][2]
                    or type(observed[item_key]['sha256']) is not str
                    or not re.fullmatch(r'[0-9a-f]{64}', observed[item_key]['sha256'])):
                _fail('file_identity_invalid')
            if item_key != key and observed[item_key] != source_summary[item_key]:
                _fail('foreign_native_delta')
            result[item_key]['sha256'] = observed[item_key]['sha256']
            result[item_key]['identity'] = observed[item_key]['identity']
        if self._summary(result) != observed:
            _fail('reconstruction_mismatch')
        return result

    def _advance_config(self, states, payload, change):
        """Replay exact accepted full target rows; retain entries list order."""
        key = 'core.config_entries'
        entry_id = change.before['identity']['entry_id']
        result = deepcopy(states)
        rows, index = self._row(result[key]['document'], 'config', entry_id)
        if (type(payload['source_index']) is not int or payload['source_index'] != index
                or type(payload['result_index']) is not int or payload['result_index'] != index):
            _fail('native_order_mismatch')
        mutation = NativeConfigMutation(**payload['mutation'])
        audit = NativeConfigEffectAudit(**payload['audit'])
        rows[index] = _loads(mutation.after_json.encode())
        direction = 'forward' if payload['binding']['direction'] == 'forward' else 'reverse'
        if (audit.source_sha256 != states[key]['sha256']
                or audit.result_sha256 != payload['result'][key]['sha256']):
            _fail('audit_binding_mismatch')
        source_raw, result_raw = _json(states[key]['document']), _json(result[key]['document'])
        content_audit = NativeConfigEffectAudit(audit.entry_id, audit.direction,
            _sha(source_raw), _sha(result_raw), audit.prepared_sha256,
            audit.modified_at_before, audit.modified_at_after)
        validate_config_transition(source_raw, result_raw, change, version=self.version,
            direction=direction, native_effect_audit=content_audit, native_mutation=mutation)
        observed = payload['result']
        source_summary = self._summary(states)
        for item_key in KEYS:
            identity = observed[item_key]['identity']
            if (type(identity) is not list or len(identity) != 3
                    or any(type(value) is not int or value < 0 for value in identity)
                    or identity[1] == 0 or not stat.S_ISREG(identity[2])
                    or identity[0] != states[item_key]['identity'][0]
                    or identity[2] != states[item_key]['identity'][2]
                    or type(observed[item_key]['sha256']) is not str
                    or not re.fullmatch(r'[0-9a-f]{64}', observed[item_key]['sha256'])):
                _fail('file_identity_invalid')
            if item_key != key and observed[item_key] != source_summary[item_key]:
                _fail('foreign_native_delta')
            result[item_key]['sha256'] = observed[item_key]['sha256']
            result[item_key]['identity'] = identity
        if self._summary(result) != observed:
            _fail('reconstruction_mismatch')
        return result

    def _cache_key(self):
        self.store._ready()
        return tuple((key, row['digest'], _digest(row['payload']))
                     for key, row in self.store.rows.items())

    def _remember(self, result):
        # Authenticate each event once for this exact cache generation.  The
        # retained tree is detached and compared in full (including JSON types
        # and signed zero) on every reuse; it contains no live HA observations.
        frozen = _bounded_event_snapshot(self.store.rows)
        keys = tuple(self.store.rows)
        token = self._cache_key()
        if (any(expected != actual for _, expected, actual in token)
                or tuple(self.store.rows) != keys
                or (frozen is not None and not _exact_json_equal(self.store.rows, frozen))):
            _fail('event_digest_mismatch')
        cache = (token, result)
        self._cache = cache
        if frozen is None:
            self._cache_rows_check = None
        else:
            def unchanged(candidate):
                self.store._ready()
                return (candidate is cache and tuple(self.store.rows) == keys
                        and _exact_json_equal(self.store.rows, frozen))
            self._cache_rows_check = unchanged
        return result

    def install_cold_projection(self, projection):
        """Bind one already qualified native observation to this chain instance."""
        if self._cold_projection is not None or type(projection) is not dict:
            _fail('cold_projection_binding')
        self._cold_projection = deepcopy(projection)
        self._cache = None
        self._reconstruct()

    @trace_call("reconstruct")
    def _reconstruct(self):
        if self.store.read(self.root_id) != {'digest': self.root_digest, 'payload': self.root}:
            _fail('root_binding_mismatch')
        # Even a cached reconstruction must resolve the ORIGINAL preparations.
        for index in range(len(self.plan.steps)):
            self._original_change(index)
        if (self._cache is not None and self._cache_rows_check is not None
                and self._cache_rows_check(self._cache)):
            return self._cache[1]
        token = self._cache_key()
        for _, expected_digest, actual_digest in token:
            if expected_digest != actual_digest:
                _fail('event_digest_mismatch')
        if self._cache is not None and self._cache[0] == token:
            return self._cache[1]
        states, completed = self._initial(), {}
        self._effective_cold = None
        yaml_sources = self._initial_sources() if (self.yaml_index is not None
                        or any(step.adapter == 'dashboard' for step in self.plan.steps)) else None
        head, sequence, pending = self.root_digest, 0, None
        self._setup_history = []
        self._setup_positions = {head: {}}
        events = []
        self.store._ready()
        for key, row in self.store.rows.items():
            payload = row['payload']
            if type(payload) is dict and payload.get('chain') == self.root_id:
                events.append((key, row))
        while events:
            foreign = [(key, row) for key, row in events
                       if row['payload'].get('kind') == 'foreign_device_delta'
                       and row['payload'].get('sequence') == sequence]
            if foreign:
                if len(foreign) != 1 or pending is not None:
                    _fail('chain_graph_invalid')
                key, row = foreign[0]
                if key != _event_id(['foreign_device_delta', self.root_id, head]):
                    _fail('foreign_device_binding_mismatch')
                states = self._foreign_device_advance(states, row['payload'], head, sequence)
                events.remove((key, row))
                head, sequence = row['digest'], sequence + 1
                self._setup_positions[head] = dict(completed)
                continue
            intents = [(key, row) for key, row in events
                       if row['payload'].get('kind') in ('registry_intent', 'yaml_intent', 'helper_setup_intent', 'powercalc_energy_intent', 'dashboard_intent')
                       and row['payload'].get('sequence') == sequence]
            if len(intents) != 1:
                _fail('chain_graph_invalid')
            ikey, irow = intents[0]
            intent = irow['payload']
            if intent['kind'] == 'helper_setup_intent':
                from .native_helper_setup_receipts import (validate_intent,
                    setup_slot, fold_receipt)
                validate_intent(self, intent, ikey, states, head, sequence,
                                completed, self._setup_history)
                events.remove((ikey, irow))
                rkey = setup_slot(self, 'receipt', intent['activation'])
                matches = [(key, row) for key, row in events if key == rkey]
                if not matches:
                    pending = (ikey, irow['digest'])
                    if events:
                        _fail('unresolved_chain_fork')
                    break
                if len(matches) != 1:
                    _fail('chain_graph_invalid')
                _, rrow = matches[0]
                receipt = rrow['payload']
                if (receipt.get('kind') != 'helper_setup_receipt'
                        or receipt.get('intent') != [ikey, irow['digest']]
                        or receipt.get('binding') != intent['binding']
                        or receipt.get('chain') != self.root_id
                        or type(receipt.get('sequence')) is not int
                        or receipt['sequence'] != sequence
                        or receipt.get('source_chain') != head):
                    _fail('receipt_binding_mismatch')
                states = fold_receipt(self, states, intent, receipt)
                if yaml_sources is not None:
                    for native_key, native_value in states.items():
                        yaml_sources['.storage/' + native_key][:4] = [
                            native_value['sha256'], *native_value['identity']]
                events.remove((rkey, rrow))
                head, sequence = rrow['digest'], sequence + 1
                self._setup_history.append((head, receipt))
                self._setup_positions[head] = dict(completed)
                continue
            binding = intent['binding']
            index, direction = binding['index'], binding['direction']
            if (type(index) is not int or not 0 <= index < len(self.plan.steps)
                    or direction not in ('forward', 'rollback')
                    or intent['source_chain'] != head or intent['source'] != self._summary(states)
                    or ikey != self._slot('intent', index, direction)):
                _fail('intent_binding_mismatch')
            yaml = self.plan.steps[index].adapter == 'yaml'
            energy = self.plan.steps[index].adapter == 'energy'
            dashboard = self.plan.steps[index].adapter == 'dashboard'
            expected_intent = ('yaml_intent' if yaml else 'powercalc_energy_intent' if energy
                               else 'dashboard_intent' if dashboard else 'registry_intent')
            if (intent['kind'] != expected_intent
                    or yaml and intent.get('input_source') != yaml_sources):
                _fail('intent_binding_mismatch')
            context = self._historical_context(binding)
            if self._context(context) != binding:
                _fail('intent_binding_mismatch')
            self._phase_state(context, completed)
            events.remove((ikey, irow))
            rkey = self._slot('receipt', index, direction)
            matches = [(key, row) for key, row in events if key == rkey]
            if not matches:
                pending = (ikey, irow['digest'])
                if events:
                    _fail('unresolved_chain_fork')
                break
            if len(matches) != 1:
                _fail('chain_graph_invalid')
            _, rrow = matches[0]
            receipt = rrow['payload']
            expected_receipt = ('yaml_receipt' if yaml else 'powercalc_energy_receipt' if energy
                                else 'dashboard_receipt' if dashboard else 'registry_receipt')
            if (receipt.get('kind') != expected_receipt
                    or receipt.get('intent') != [ikey, irow['digest']]
                    or receipt.get('binding') != binding
                    or receipt.get('sequence') != sequence
                    or receipt.get('source_chain') != head):
                _fail('receipt_binding_mismatch')
            if energy:
                from .powercalc_energy_receipts import fold_energy_receipt
                yaml_sources = fold_energy_receipt(self, states, yaml_sources, intent, receipt)
            elif dashboard:
                from .dashboard_receipts import fold_receipt
                yaml_sources = fold_receipt(self, states, yaml_sources, intent, receipt)
            elif yaml:
                if receipt.get('result') != self._summary(states):
                    _fail('foreign_native_delta')
                from .powercalc_setup_receipts import validate_setup_receipt
                validate_setup_receipt(self, receipt, self._original_change(index))
                yaml_sources = fold_yaml_calls(self._original_change(index), yaml_sources,
                    receipt['calls'], direction, receipt.get('call_operation_ids'))
                if receipt.get('input_result') != yaml_sources:
                    _fail('yaml_reconstruction_mismatch')
            else:
                states = self._advance(states, receipt, self._original_change(index))
                if yaml_sources is not None:
                    for native_key, native_value in states.items():
                        yaml_sources['.storage/' + native_key][:4] = [
                            native_value['sha256'], *native_value['identity']]
            completed[index] = direction
            events.remove((rkey, rrow))
            head, sequence = rrow['digest'], sequence + 1
            self._setup_history.append((head, receipt))
            self._setup_positions[head] = dict(completed)
            if completed == {i: 'forward' for i in range(len(self.plan.steps))}:
                key = _event_id(['controlled_pc_inverse', self.root_id, head])
                admission = self.store.read(key)
                persisted = None
                if admission is not None and 'cold_registry' in admission['payload']:
                    payload = admission['payload']
                    from .powercalc_source_receipts import _composition
                    from .controlled_powercalc_composition import ControlledPowercalcComposition
                    composition = _composition(self)
                    expected = {'kind': 'controlled_powercalc_inverse_admission', 'schema': 1,
                        'root': self.root_id, 'operation_id': self.operation_id,
                        'fingerprint': self.plan.fingerprint, 'forward_head': head,
                        'population': [list(item) for item in composition.population],
                        'cold_registry': payload['cold_registry']}
                    if (type(composition) is not ControlledPowercalcComposition
                            or admission != {'digest': _digest(expected), 'payload': expected}):
                        _fail('cold_admission_binding')
                    persisted = payload['cold_registry']
                if persisted is not None and self._cold_projection is not None and persisted != self._cold_projection:
                    _fail('cold_projection_changed')
                projection = persisted if persisted is not None else self._cold_projection
                if projection is not None:
                    from .controlled_powercalc_cold_registry import apply_projection
                    states = apply_projection(states, head, self._setup_history, projection)
                    self._effective_cold = deepcopy(projection)
                    if yaml_sources is not None:
                        native = states['core.entity_registry']
                        yaml_sources['.storage/core.entity_registry'][:4] = [native['sha256'], *native['identity']]
        return self._remember((states, head, sequence, completed, pending))

    def _historical_context(self, binding):
        from .transaction import Record
        return PhaseContext(Record(self.operation_id, self.plan, binding['status'],
                                   tuple(binding['phases']), direction=binding['direction'],
                                   restore_attempted=binding.get('restore_attempted')),
                            binding['index'])

    def _script_reverse_order(self):
        """Typed Script inverse keeps its registry key aligned with YAML reload."""
        from .controlled_script_composition import ControlledScriptComposition
        stored = self.preparations.plans.get(self.plan.native_inputs[0])
        payload = stored.get('payload') if type(stored) is dict else None
        encoded = payload.get('composition') if type(payload) is dict else None
        if type(encoded) is not dict or encoded.get('profile') != 'template_controlled_script_reload_v1':
            return None
        baseline, composition = self.preparations.resolve_composition(self.plan.native_inputs)
        if type(composition) is not ControlledScriptComposition:
            return None
        if baseline != self.baseline:
            _fail('script_reverse_composition_changed')
        forward = {i: 'forward' for i in range(len(self.plan.steps))}
        heads = [head for head, positions in self._setup_positions.items() if positions == forward]
        if len(heads) != 1:
            return None
        adapters = tuple(step.adapter for step in self.plan.steps)
        if (not adapters or any(name not in ('registry', 'helpers', 'dashboard', 'yaml') for name in adapters)
                or adapters.count('yaml') != 1 or adapters[-1] != 'yaml'):
            _fail('script_reverse_order_invalid')
        order = tuple(index for kind in ('registry', 'helpers', 'dashboard', 'yaml')
                      for index in reversed(range(len(adapters))) if adapters[index] == kind)
        if len(order) != len(adapters) or len(set(order)) != len(adapters):
            _fail('script_reverse_order_invalid')
        return order

    def _powercalc_reverse_order(self):
        """Only a validated inverse root can select Powercalc's staged order."""
        if self._powercalc_preparation_snapshot is None:
            return None
        from .powercalc_composition import PowercalcComposition
        from .controlled_powercalc_composition import ControlledPowercalcComposition
        baseline, composition = self.preparations.resolve_composition(self.plan.native_inputs)
        if type(composition) not in (PowercalcComposition, ControlledPowercalcComposition) or baseline != self.baseline:
            _fail('powercalc_reverse_composition_changed')
        forward_positions = {i: 'forward' for i in range(len(self.plan.steps))}
        heads = [head for head, positions in self._setup_positions.items() if positions == forward_positions]
        if len(heads) != 1:
            return None
        if type(composition) is ControlledPowercalcComposition:
            key = _event_id(['controlled_pc_inverse', self.root_id, heads[0]])
            row = self.store.read(key)
            if row is None:
                return None
            expected = {'kind': 'controlled_powercalc_inverse_admission', 'schema': 1,
                        'root': self.root_id, 'operation_id': self.operation_id,
                        'fingerprint': self.plan.fingerprint, 'forward_head': heads[0],
                        'population': [list(item) for item in composition.population]}
            if self._effective_cold is not None:
                expected['cold_registry'] = self._effective_cold
            if row != {'digest': _digest(expected), 'payload': expected}:
                _fail('controlled_powercalc_inverse_admission_changed')
            order = tuple(index for kind in ('registry', 'helpers', 'energy', 'dashboard', 'yaml')
                          for index in reversed(range(len(self.plan.steps)))
                          if self.plan.steps[index].adapter == kind)
            if len(order) != len(self.plan.steps) or not order or self.plan.steps[order[-1]].adapter != 'yaml':
                _fail('powercalc_reverse_order_invalid')
            return order
        key = _event_id(['powercalc_lifecycle_rollback', self.operation_id,
                         self.plan.fingerprint, heads[0]])
        row = self.store.read(key)
        if row is None:
            return None
        from .powercalc_lifecycle import validate_reverse_root
        validate_reverse_root(self, (key, row['digest']))
        order = tuple(index for kind in ('registry', 'helpers', 'energy', 'dashboard', 'yaml')
                      for index in reversed(range(len(self.plan.steps)))
                      if self.plan.steps[index].adapter == kind)
        if (len(order) != len(self.plan.steps) or not order
                or self.plan.steps[order[-1]].adapter != 'yaml'
                or sum(step.adapter == 'yaml' for step in self.plan.steps) != 1):
            _fail('powercalc_reverse_order_invalid')
        return order

    def _phase_state(self, context, completed):
        forward = context.record.direction == 'forward'
        special = None if forward else (self._script_reverse_order() or self._powercalc_reverse_order())
        for index, phase in enumerate(context.record.phases):
            if index == context.index:
                expected = None if forward else 'forward'
                if completed.get(index) != expected:
                    _fail('phase_receipt_mismatch')
                continue
            expected = {'verified': 'forward', 'undone': 'rollback', 'pending': None}.get(phase, 'invalid')
            if expected == 'invalid' or completed.get(index) != expected:
                _fail('phase_receipt_mismatch')
            if forward and phase != ('verified' if index < context.index else 'pending'):
                _fail('phase_order_mismatch')
            if not forward and special is None and index > context.index and phase not in ('pending', 'undone'):
                _fail('phase_order_mismatch')
        if special is not None:
            at = special.index(context.index)
            if any(context.record.phases[index] != ('undone' if pos < at else 'verified')
                   for pos, index in enumerate(special) if index != context.index):
                _fail('special_reverse_phase_order_mismatch')

    def _observe(self, observations, states):
        if (type(observations) is not tuple or len(observations) != 3
                or any(type(obs) is not RegistryRawObservation for obs in observations)
                or tuple(obs.key for obs in observations) != KEYS):
            _fail('observations_invalid')
        for obs in observations:
            identity = obs.identity
            if (type(identity) is not tuple or len(identity) != 3
                    or any(type(value) is not int or value < 0 for value in identity)
                    or identity[1] == 0 or not stat.S_ISREG(identity[2])):
                _fail('file_identity_invalid')
            expected = states[obs.key]
            document = _loads(obs.raw)
            if (list(identity) != expected['identity'] or _sha(obs.raw) != expected['sha256']
                    or _json(document) != _json(expected['document'])):
                _fail('source_observation_mismatch')

    def expected(self, context: PhaseContext,
                 observations: tuple[RegistryRawObservation, ...]) -> str:
        """Read-only full-image check; never releases YAML fences or closes AC."""
        if (type(context) is not PhaseContext or context.record.operation_id != self.operation_id
                or context.record.plan != self.plan):
            _fail('phase_binding_mismatch')
        states, head, _, completed, pending = self._reconstruct()
        if pending is not None:
            _fail('unknown_unresolved_intent')
        for index, phase in enumerate(context.record.phases):
            expected = {'verified': 'forward', 'undone': 'rollback', 'pending': None}.get(phase, 'invalid')
            if expected == 'invalid' or completed.get(index) != expected:
                _fail('phase_receipt_mismatch')
        self._observe(observations, states)
        return head  # Evidence chain digest only; not authorization.

    def verify_initial(self, observations):
        """Read-only preflight before Coordinator creates its journal record."""
        states, head, sequence, completed, pending = self._reconstruct()
        delta = self.store.read(_event_id(['foreign_device_delta', self.root_id, self.root_digest]))
        pristine_delta = (sequence == 1 and delta is not None and head == delta['digest']
                          and delta['payload'].get('kind') == 'foreign_device_delta')
        if (sequence and not pristine_delta) or completed or pending is not None:
            _fail('initial_chain_not_pristine')
        self._observe(observations, states)
        return head

    def accepted_documents(self):
        """Detached runtime expectations from ORIGINAL + accepted deltas only.

        Pending intent adds no delta. These images are not live observations,
        effect authorization or a replacement for any physical source fence.
        """
        states, _, _, _, _ = self._reconstruct()
        return {key: deepcopy(value['document']) for key, value in states.items()}

    def accepted_runtime_documents(self, *, include_devices=False, include_entries=False):
        """Detached collections used by a synchronous runtime census only.

        Full accepted-state and physical fences remain independent of this
        projection. No internal mutable value leaves the reconstruction.
        """
        states, _, _, _, _ = self._reconstruct()
        entity = states['core.entity_registry']['document']['data']['entities']
        result = {'core.entity_registry': {'data': {'entities': deepcopy(entity)}}}
        if include_devices:
            result['core.device_registry'] = deepcopy(states['core.device_registry']['document'])
        if include_entries:
            result['core.config_entries'] = deepcopy(states['core.config_entries']['document'])
        return result

    def accepted_registry_id_positions(self):
        """Detached scalar registry identities for a freshly checked prefix."""
        states, _, _, _, _ = self._reconstruct()
        rows = states['core.entity_registry']['document']['data']['entities']
        return tuple((deepcopy(row['id']), deepcopy(row.get('entity_id'))) for row in rows)

    def verify_intent_source(self, intent, context, observations):
        """Final full source fence after intent ACK, immediately before API."""
        if not self.writable or intent is not self.active:
            _fail('intent_not_live')
        binding = self._context(context)
        states, _, _, _, pending = self._reconstruct()
        row = self.store.read(intent.reference[0])
        if (pending != intent.reference or row['digest'] != intent.reference[1]
                or row['payload']['binding'] != binding):
            _fail('intent_binding_mismatch')
        self._observe(observations, states)

    def position(self, context, observations):
        """Read-only phase proof, including receipt ACK before journal ACK.

        A confirmed receipt may precede verified/undone in the journal. This
        permits reconciliation of that exact effect, never a new writer/replay.
        An unresolved sidecar intent still refuses even if raw looks correct.
        """
        if (type(context) is not PhaseContext
                or context.record.operation_id != self.operation_id
                or context.record.plan != self.plan):
            _fail('phase_binding_mismatch')
        states, _, _, completed, pending = self._reconstruct()
        if pending is not None:
            _fail('unknown_unresolved_intent')
        unresolved = 0
        for index, phase in enumerate(context.record.phases):
            actual = completed.get(index)
            if phase == 'intent' and context.record.direction == 'forward':
                allowed = (None, 'forward')
                unresolved += 1
            elif phase == 'undo_intent' and context.record.direction == 'rollback':
                allowed = ('forward', 'rollback')
                unresolved += 1
            else:
                expected = {'verified': 'forward', 'undone': 'rollback', 'pending': None}
                if phase not in expected:
                    _fail('phase_receipt_mismatch')
                allowed = (expected[phase],)
            if actual not in allowed:
                _fail('phase_receipt_mismatch')
        if unresolved > 1:
            _fail('phase_receipt_mismatch')
        self._observe(observations, states)
        return 'after' if completed.get(context.index) == 'forward' else 'before'

    async def begin(self, context: PhaseContext,
                    observations: tuple[RegistryRawObservation, ...]) -> RegistryIntent:
        if not self.writable:
            _fail('reopen_read_only')
        binding = self._context(context)
        if context.step.adapter == 'yaml':
            _fail('yaml_requires_aggregate_api')
        states, head, sequence, completed, pending = self._reconstruct()
        if pending is not None or self.active is not None:
            _fail('unknown_unresolved_intent')
        self._phase_state(context, completed)
        self._observe(observations, states)
        payload = {'kind': 'registry_intent', 'chain': self.root_id,
                   'binding': binding, 'source_chain': head, 'sequence': sequence,
                   'source': self._summary(states)}
        ref = await self.store.create(self._slot('intent', context.index,
                                                context.record.direction), payload)
        self.active = RegistryIntent(ref)
        self._remember((states, head, sequence, completed, ref))
        return self.active

    async def complete(self, intent: RegistryIntent, context: PhaseContext,
                       before: tuple[RegistryRawObservation, ...],
                       after: tuple[RegistryRawObservation, ...], *,
                       mutation: NativeRegistryMutation | NativeConfigMutation,
                       audit: NativeRegistryEffectAudit | NativeConfigEffectAudit,
                       placeholder_stamp=None, escrow_root_reference=None,
                       powercalc_source_effect=None, powercalc_group_effect=None,
                       controlled_powercalc_handoff=None) -> tuple[str, str]:
        """Persist receipt only from actual call rows + full independent reads.

        No effect is performed here. Caller performs fresh auth/lock checks after
        begin's await, and must persist verified/undone only after this succeeds.
        A readback lacking the original mutation stamp cannot complete an intent.
        """
        if not self.writable or type(intent) is not RegistryIntent or intent is not self.active:
            _fail('intent_not_live')
        binding = self._context(context)
        if context.step.adapter == 'yaml':
            _fail('yaml_requires_aggregate_api')
        states, head, sequence, completed, pending = self._reconstruct()
        row = self.store.read(intent.reference[0])
        if (pending != intent.reference or row['digest'] != intent.reference[1]
                or row['payload']['binding'] != binding):
            _fail('intent_binding_mismatch')
        self._observe(before, states)
        change = self._original_change(context.index)
        config = type(change) in (PreparedHelper, PreparedPowercalcGroupMetadata)
        kind = 'config' if config else change.kind
        identity = change.before['identity']['entry_id'] if config else change.identity
        key = 'core.config_entries' if config else 'core.' + change.kind + '_registry'
        if config:
            if type(mutation) is not NativeConfigMutation or type(audit) is not NativeConfigEffectAudit:
                _fail('mutation_invalid')
        elif (type(mutation) is not NativeRegistryMutation
                or (mutation.kind, mutation.identity) != (change.kind, change.identity)
                or type(audit) is not NativeRegistryEffectAudit):
            _fail('mutation_invalid')
        if (type(after) is not tuple or len(after) != 3
                or any(type(obs) is not RegistryRawObservation for obs in after)
                or tuple(obs.key for obs in after) != KEYS):
            _fail('observations_invalid')
        result_states = deepcopy(states)
        for obs in after:
            result_states[obs.key] = {'document': _loads(obs.raw), 'sha256': _sha(obs.raw),
                                      'identity': list(obs.identity)}
        self._observe(after, result_states)  # Strict identity shape, including bool rejection.
        foreign = None
        if ((kind == 'entity' and binding['direction'] == 'forward' or kind == 'device')
                and self._foreign_device_eligible() and not any((placeholder_stamp,
                    escrow_root_reference, powercalc_source_effect, powercalc_group_effect,
                    controlled_powercalc_handoff))
                and result_states[KEYS[1]] != states[KEYS[1]]
                and (kind != 'device' or self._device_has_foreign_rows(states, result_states, mutation))):
            device = after[1]
            foreign = {'kind': 'foreign_device_delta', 'schema': 1, 'chain': self.root_id,
                       'operation_id': self.operation_id, 'fingerprint': self.plan.fingerprint,
                       'source_chain': head, 'sequence': sequence, 'source': self._summary(states),
                       'raw': base64.b64encode(device.raw).decode('ascii'),
                       'identity': list(device.identity)}
            foreign_states = self._foreign_device_advance(states, foreign, head, sequence,
                owned=mutation if kind == 'device' else None)
        else:
            foreign_states = states
        for obs in after:
            old = foreign_states[obs.key]
            if (obs.identity[0] != old['identity'][0] or obs.identity[2] != old['identity'][2]
                    or obs.key != key and result_states[obs.key] != old):
                _fail('foreign_native_delta')
        source = next(obs.raw for obs in before if obs.key == key)
        result = next(obs.raw for obs in after if obs.key == key)
        direction = 'forward' if binding['direction'] == 'forward' else 'reverse'
        if config:
            validate_config_transition(source, result, change, version=self.version,
                direction=direction, native_effect_audit=audit, native_mutation=mutation)
        else:
            from .powercalc_group_own_id import PowercalcGroupOwnID
            from .controlled_powercalc_registry import ControlledPowercalcRegistryNode
            group_effect = (type(powercalc_group_effect) in (PowercalcGroupOwnID, ControlledPowercalcRegistryNode)
                            and powercalc_group_effect.change == change
                            and powercalc_group_effect.mutation is mutation
                            and powercalc_group_effect.stage == 'recorded')
            if foreign is not None and kind == 'device':
                if audit.source_sha256 != _sha(source) or audit.result_sha256 != _sha(result):
                    _fail('audit_binding_mismatch')
                projected = deepcopy(states[key]['document'])
                rows, index = self._row(projected, 'device', identity)
                rows[index] = _loads(mutation.after_json.encode())
                semantic_source, semantic_result = _json(states[key]['document']), _json(projected)
                semantic_audit = NativeRegistryEffectAudit(audit.kind, audit.identity, audit.direction,
                    _sha(semantic_source), _sha(semantic_result), audit.prepared_sha256,
                    audit.modified_at_before, audit.modified_at_after)
                validate_registry_transition(semantic_source, semantic_result, change,
                    version=self.version, direction=direction, native_effect_audit=semantic_audit,
                    powercalc_group_effect=group_effect)
            else:
                validate_registry_transition(source, result, change, version=self.version,
                                             direction=direction, native_effect_audit=audit,
                                             powercalc_group_effect=group_effect)
        for document, stamp in ((states[key]['document'], mutation.before_json),
                                (result_states[key]['document'], mutation.after_json)):
            rows, index = self._row(document, kind, identity)
            if _json(rows[index]) != _json(_loads(stamp.encode())):
                _fail('mutation_observation_mismatch')
        payload = {'kind': 'registry_receipt', 'chain': self.root_id,
                   'binding': binding, 'source_chain': head, 'sequence': sequence,
                   'intent': list(intent.reference), 'mutation': asdict(mutation),
                   'audit': asdict(audit), 'result': self._summary(result_states)}
        if foreign is not None:
            payload['foreign_device_delta'] = foreign
        if controlled_powercalc_handoff is not None:
            from .controlled_powercalc_handoff import ControlledPowercalcHandoff
            if (type(controlled_powercalc_handoff) is not ControlledPowercalcHandoff
                    or controlled_powercalc_handoff.chain is not self
                    or controlled_powercalc_handoff.direction != binding['direction']):
                _fail('controlled_powercalc_handoff_required')
            controlled_powercalc_handoff.require_inactive()
            payload['controlled_powercalc_handoff'] = list(controlled_powercalc_handoff.receipt)
        if placeholder_stamp is not None or escrow_root_reference is not None:
            from .native_helper_placeholder_receipts import encode_placeholder_subeffect
            payload['own_helper_placeholder'] = encode_placeholder_subeffect(
                placeholder_stamp, escrow_root_reference)
        if powercalc_source_effect is not None:
            from .powercalc_source_transition import PowercalcSourceTransition
            if type(powercalc_source_effect) is not PowercalcSourceTransition:
                _fail('powercalc_source_effect_required')
            payload['powercalc_source_transition'] = list(
                powercalc_source_effect.claim(self, intent, context, mutation))
        if powercalc_group_effect is not None:
            from .powercalc_group_own_id import PowercalcGroupOwnID
            from .controlled_powercalc_registry import ControlledPowercalcRegistryNode
            if type(powercalc_group_effect) not in (PowercalcGroupOwnID, ControlledPowercalcRegistryNode):
                _fail('powercalc_group_effect_required')
            field = ('controlled_powercalc_group' if type(powercalc_group_effect) is ControlledPowercalcRegistryNode
                     else 'powercalc_group_own_id')
            payload[field] = list(powercalc_group_effect.claim(self, intent, context, mutation))
        payload['source_index'] = self._row(states[key]['document'], kind, identity)[1]
        payload['result_index'] = self._row(result_states[key]['document'], kind, identity)[1]
        if self._summary(self._advance(states, payload, change)) != self._summary(result_states):
            _fail('reconstruction_mismatch')
        ref = await self.store.create(self._slot('receipt', context.index,
                                                context.record.direction), payload)
        self.active = None
        next_completed = {**completed, context.index: binding['direction']}
        self._setup_history.append((ref[1], payload))
        self._setup_positions[ref[1]] = dict(next_completed)
        # Preserve the existing validated-prefix cache: each ordinary completion
        # must not replay every prior multi-MiB document solely to update history.
        self._remember((result_states, ref[1], sequence + 1, next_completed, None))
        if powercalc_source_effect is not None:
            powercalc_source_effect.completed(ref)
        if powercalc_group_effect is not None:
            powercalc_group_effect.completed(ref)
        return ref

    async def begin_powercalc_energy(self, context, observations, energy, cost_before=None):
        from .powercalc_energy_receipts import begin
        return await begin(self, context, observations, energy, cost_before)

    async def complete_powercalc_energy(self, intent, context, before, after, witness):
        from .powercalc_energy_receipts import complete
        return await complete(self, intent, context, before, after, witness)

    async def begin_dashboard(self, context, observations, dashboard):
        from .dashboard_receipts import begin
        return await begin(self, context, observations, dashboard)

    async def complete_dashboard(self, intent, context, before, after, witness):
        from .dashboard_receipts import complete
        return await complete(self, intent, context, before, after, witness)

    async def begin_helper_setup(self, context, observations, *, lifecycle, entry_id):
        from .native_helper_setup_receipts import begin
        return await begin(self, context, observations, lifecycle=lifecycle, entry_id=entry_id)

    def verify_helper_setup_source(self, intent, context, observations):
        from .native_helper_setup_receipts import verify_source
        return verify_source(self, intent, context, observations)

    async def complete_helper_setup(self, intent, context, before, after, *, audit):
        from .native_helper_setup_receipts import complete
        return await complete(self, intent, context, before, after, audit=audit)

    def verify_setup_authorization(self, authorization):
        from .native_helper_setup_receipts import verify_authorization
        return verify_authorization(self, authorization)

    def _initial_sources(self):
        sources = initial_sources(self.original_receipt, self.root.get('yaml_original_metadata', {}))
        for path, value in self.root.get('dashboard_original_metadata', {}).items():
            if path not in sources or sources[path][:4] != value[:4]:
                _fail('dashboard_original_source_missing')
            sources[path] = list(value)
        if any(step.adapter == 'energy' for step in self.plan.steps):
            from .powercalc_composition import PowercalcComposition
            from .controlled_powercalc_composition import ControlledPowercalcComposition
            from .native_template_state_yaml import retained_powercalc_original
            composition = retained_powercalc_original(self)
            if composition is None:
                baseline, composition = self.preparations.resolve_composition(self.plan.native_inputs)
            else:
                baseline = self.baseline
            if (baseline != self.baseline or type(composition) not in (PowercalcComposition, ControlledPowercalcComposition)
                    or composition.energy_original_physical is None):
                _fail('powercalc_energy_original_missing')
            sources['.storage/energy'] = list(composition.energy_original_physical)
        return sources

    def matches_input_state(self, state, *, documents_only=False):
        """Compare all accepted evidence without allocating detached images.

        This is an internal comparison, never admission of client evidence or a
        live observation. Reconstruct validates preparations and receipts each
        time. Public getters and newly created states remain detached.
        """
        if (type(state) is not AcceptedInputState
                or state.original_json != self.baseline.receipt_json):
            return False
        states, head, _, _, pending = self._reconstruct()
        documents = {key: value['document'] for key, value in states.items()}
        if state._documents != documents:
            return False
        if documents_only:
            return True
        if pending is not None:
            _fail('unknown_unresolved_intent')
        return (state._live_check is None and state.head == head
                and state._sources == self._input_sources(states))

    def _input_sources(self, states):
        sources = self._initial_sources()
        # Follow the same validated sequence, never dict insertion order.
        rows = sorted((row['payload'] for row in self.store.rows.values()
                       if row['payload'].get('chain') == self.root_id
                       and row['payload'].get('kind') in ('yaml_receipt', 'powercalc_energy_receipt', 'dashboard_receipt')),
                      key=lambda payload: payload['sequence'])
        for payload in rows:
            if payload['kind'] == 'powercalc_energy_receipt':
                sources['.storage/energy'] = list(payload['energy_after']['physical'])
            elif payload['kind'] == 'dashboard_receipt':
                change = self._original_change(payload['binding']['index'])
                sources['.storage/' + change.before.dashboard.key] = list(payload['dashboard_after']['physical'])
            else:
                sources = fold_yaml_calls(self._original_change(payload['binding']['index']),
                    sources, payload['calls'], payload['binding']['direction'],
                    payload['call_operation_ids'])
        for key, value in states.items():
            path = '.storage/' + key
            sources[path][:4] = [value['sha256'], *value['identity']]
        return sources

    def reconstruct_inputs(self):
        """Original graph plus accepted durable deltas; pending is UNKNOWN."""
        states, head, _, _, pending = self._reconstruct()
        if pending is not None:
            _fail('unknown_unresolved_intent')
        sources = self._input_sources(states)
        # AcceptedInputState makes the single detached copy of these documents.
        return AcceptedInputState(self.baseline.receipt_json, head, sources,
            {key: value['document'] for key, value in states.items()},
            evidence_check=lambda: self._check_inputs_head(head))

    def _check_inputs_head(self, expected_head):
        # Re-resolve immutable preparations even when the caller kept a state
        # object across awaits. A native call may be currently pending in this
        # SAME writer; YAML partial calls require their dedicated live hook.
        _, head, _, _, pending = self._reconstruct()
        if head != expected_head:
            _fail('input_state_stale')
        if pending is not None:
            row = self.store.read(pending[0])
            if (not self.writable or self.active is None
                    or self.active.reference != pending):
                _fail('unknown_unresolved_intent')
            if row['payload']['kind'] == 'helper_setup_intent':
                from .native_helper_setup_receipts import HelperSetupIntent, _activation
                if type(self.active) is not HelperSetupIntent:
                    _fail('unknown_unresolved_intent')
                live = _activation(self, self.active.lifecycle, self.active.entry_id, live=True)
                if live != {k: v for k, v in row['payload']['activation'].items() if k != 'witness'}:
                    _fail('unknown_unresolved_intent')
            elif row['payload']['kind'] != 'registry_intent':
                _fail('unknown_unresolved_intent')

    def live_yaml_inputs(self, intent, context, calls=()):
        """Only this live hook may fence actual partial calls; never recovery.

        Caller passes direct synchronous mutator returns, under its same locks.
        The returned state cannot be serialized/reopened as accepted evidence.
        """
        if not self.writable or intent is not self.active or context.step.adapter != 'yaml':
            _fail('intent_not_live')
        binding = self._context(context)
        states, head, _, _, pending = self._reconstruct()
        row = self.store.read(intent.reference[0])
        if (pending != intent.reference or row['digest'] != intent.reference[1]
                or row['payload']['binding'] != binding):
            _fail('intent_binding_mismatch')
        sources = deepcopy(row['payload']['input_source'])
        change = self._original_change(context.index)
        reverse = binding['direction'] == 'rollback'
        operations = self._yaml_operations(change, reverse)
        sources = fold_yaml_calls(change, sources, calls, binding['direction'],
                                  operations, partial=True)
        for key, value in states.items():
            sources['.storage/' + key][:4] = [value['sha256'], *value['identity']]
        # The constructor owns the detached copy, including nested values.
        return AcceptedInputState(self.baseline.receipt_json, head, sources,
            {key: value['document'] for key, value in states.items()},
            live_check=lambda: self._check_live_yaml(intent, context))

    def _check_live_yaml(self, intent, context):
        if not self.writable or intent is not self.active:
            _fail('intent_not_live')
        self._context(context)
        if self._reconstruct()[-1] != intent.reference:
            _fail('intent_binding_mismatch')

    @staticmethod
    def _yaml_operations(change, reverse):
        from .yaml_transaction import _digest as yaml_digest
        rows = tuple(reversed(change.files)) if reverse else change.files
        return ['yaml_' + yaml_digest((change.identity, row.path, reverse))[:64]
                for row in rows]

    async def begin_yaml(self, context, observations, *, input_state):
        """One YAML-last effect, caller already checked whole inputs/runtime BEFORE."""
        if not self.writable or context.step.adapter != 'yaml':
            _fail('yaml_intent_not_live')
        binding = self._context(context)
        states, head, sequence, completed, pending = self._reconstruct()
        if pending is not None or self.active is not None:
            _fail('unknown_unresolved_intent')
        self._phase_state(context, completed)
        expected = self.reconstruct_inputs()
        if type(input_state) is not AcceptedInputState or not input_state.same_evidence(expected):
            _fail('yaml_input_binding_mismatch')
        input_state.assert_current(self.original_receipt)
        self._observe(observations, states)
        payload = {'kind': 'yaml_intent', 'chain': self.root_id, 'binding': binding,
                   'source_chain': head, 'sequence': sequence, 'source': self._summary(states),
                   'input_source': expected.sources()}
        ref = await self.store.create(self._slot('intent', context.index,
                                                context.record.direction), payload)
        self.active = RegistryIntent(ref)
        return self.active

    async def complete_yaml(self, intent, context, before, after, *, calls, powercalc_setup=None):
        """After independent runtime verification; actual calls alone never prove runtime.

        No reload or manager mutation is allowed within this effect. Caller
        supplies full independently authenticated manager/disk observations.
        """
        live = self.live_yaml_inputs(intent, context, calls)
        states, head, sequence, completed, pending = self._reconstruct()
        self._observe(before, states)
        self._observe(after, states)  # Any reload native effect is unsupported.
        binding = self._context(context)
        change = self._original_change(context.index)
        operations = self._yaml_operations(change, binding['direction'] == 'rollback')
        source = self.store.read(intent.reference[0])['payload']['input_source']
        result = fold_yaml_calls(change, source, calls, binding['direction'], operations)
        live.assert_current(self.original_receipt)
        payload = {'kind': 'yaml_receipt', 'chain': self.root_id, 'binding': binding,
                   'source_chain': head, 'sequence': sequence, 'intent': list(intent.reference),
                   'calls': canonical(json.loads(_json(list(calls))))[0],
                   'call_operation_ids': operations,
                   'input_result': result, 'result': self._summary(states)}
        if powercalc_setup is not None:
            from .powercalc_phase_session import PowercalcPhaseSession
            from .controlled_powercalc_handoff import ControlledPowercalcHandoff
            if type(powercalc_setup) not in (PowercalcPhaseSession, ControlledPowercalcHandoff):
                _fail('powercalc_setup_live_phase_required')
            payload['powercalc_setup'] = list(powercalc_setup.claim_activation(self, intent, context))
        from .powercalc_setup_receipts import validate_setup_receipt
        validate_setup_receipt(self, payload, change)
        ref = await self.store.create(self._slot('receipt', context.index,
                                                context.record.direction), payload)
        self.active = None
        self._cache = None
        self._reconstruct()
        return ref
