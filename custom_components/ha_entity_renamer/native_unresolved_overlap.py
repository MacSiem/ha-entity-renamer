"""Read-only prewrite admission against unresolved receipt-chain operations.

A prefix or controlled-reload operation can keep a terminal journal record
(applied / rolled_back) while its registry/YAML receipt chain is unresolved:
a receipt is missing, or an intent has no receipt. Recovery inspection then
reports UNKNOWN / recovery_unproven and reverse refuses. Such an operation
does not block unrelated renames, but a new plan that touches any of its
entity IDs (old or new), registry IDs, unique IDs or devices is refused here,
before the review is stored, before any journal record and before every
native effect. The idle automation lifecycle keeps its own stricter global
admission (native_automation_lifecycle).
"""
from __future__ import annotations

from .prepared import composition_wire

from .transaction import Refused

REASON = 'unresolved_operation_overlap'

# Receipt-chain routes whose terminal records are inspected here. External
# state compositions are in scope only with controlled reload (checked after
# decode); every other profile keeps its existing admission.
_CHAIN_PROFILES = frozenset({
    'template_controlled_reload_v1', 'template_controlled_reload_entry_v1',
    'template_controlled_script_reload_v1', 'template_controlled_powercalc_v1',
    'template_automation_prefix_binding_v1', 'template_script_prefix_binding_v1',
    'template_external_state_binding_v1'})
_PHASE_RECEIPT = {'verified': 'forward', 'undone': 'rollback'}


def change_keys(change) -> set:
    """Footprint of one prepared registry change: IDs, registry ID, unique ID."""
    if change.kind == 'device':
        return {('device', change.identity)}
    keys = {('registry_id', change.identity)}
    for row in (change.before, change.after):
        if type(row) is not dict:
            continue
        if type(row.get('entity_id')) is str:
            keys.add(('entity_id', row['entity_id']))
        if row.get('unique_id') is not None:
            keys.add(('unique_id', row.get('platform'), str(row['unique_id'])))
        if type(row.get('id')) is str:
            keys.add(('registry_id', row['id']))
    return keys


def selection_keys(hass, mapping, entity_names=(), device_names=()) -> set:
    """Footprint of a requested selection, read from the live registries only."""
    from homeassistant.helpers import entity_registry
    registry = entity_registry.async_get(hass)
    keys = {('device', device_id) for device_id in device_names}
    for entity_id in set(mapping) | set(mapping.values()) | set(entity_names):
        keys.add(('entity_id', entity_id))
        entry = registry.async_get(entity_id)
        if entry is not None:
            keys.add(('registry_id', entry.id))
            keys.add(('unique_id', entry.platform, str(entry.unique_id)))
    return keys


def _resolved(chain, record) -> bool:
    _, _, _, completed, pending = chain._reconstruct()
    expected = {}
    for index, phase in enumerate(record.phases):
        if phase == 'pending':
            continue
        if phase not in _PHASE_RECEIPT:
            return False
        expected[index] = _PHASE_RECEIPT[phase]
    return pending is None and completed == expected


async def async_unresolved_footprint(hass, preparations, journal):
    """Return the footprint of unresolved terminal chain operations.

    Returns None when an in-scope operation is unresolved and its footprint
    cannot be decoded; callers then refuse every plan (fail closed).
    """
    from .native_registry_receipts import (RegistryReceiptChain, _event_id,
                                           native_registry_receipt_store)
    from .native_template_yaml_server import _controlled_reload, _script_prefix_composition
    from .prepared import decode_change
    footprint, store = set(), None
    for record in await journal.all():
        if record.status not in ('applied', 'rolled_back'):
            continue  # Non-terminal records already block every plan.
        reference = record.plan.native_inputs
        if type(reference) is not tuple or len(reference) != 3 or type(reference[0]) is not str:
            continue
        row = preparations.plans.get(reference[0])
        if type(row) is not dict or row.get('digest') != reference[1]:
            continue
        encoded = composition_wire(row['payload'], reference[1]) if type(row.get('payload')) is dict else None
        if type(encoded) is not dict or encoded.get('profile') not in _CHAIN_PROFILES:
            continue
        try:
            baseline, composition = preparations.resolve_composition(reference)
        except Exception:
            return None
        if not (_controlled_reload(composition) or _script_prefix_composition(composition)):
            continue
        try:
            digests = dict(composition.prepared_digests)
            keys = set()
            for step in record.plan.steps:
                if step.adapter != 'registry':
                    continue
                keys |= change_keys(decode_change(
                    preparations.resolve(step.prepared_ref, digests[step.prepared_ref])))
        except Exception:
            return None
        if store is None:
            store = native_registry_receipt_store(hass, preparations)
            await store.initialize()
        try:
            if store.read(_event_id(['root', record.operation_id, record.plan.fingerprint])) is None:
                resolved = False
            else:
                chain = RegistryReceiptChain.reopen(store, record.operation_id, record.plan,
                                                    baseline.receipt, digests)
                resolved = _resolved(chain, record)
        except Exception:
            resolved = False
        if not resolved:
            footprint |= keys
    return footprint


async def async_assert_no_unresolved_overlap(hass, preparations, journal, keys) -> None:
    """Refuse a plan whose footprint meets an unresolved chain operation."""
    footprint = await async_unresolved_footprint(hass, preparations, journal)
    if footprint is None or footprint & set(keys):
        raise Refused(REASON)
