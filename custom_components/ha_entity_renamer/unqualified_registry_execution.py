"""Limited registry API execution with durable intent and no replay."""
import uuid

from .unqualified_registry_journal import fingerprint, reverse_plan
from .unqualified_registry_preview import preview


class Refused(ValueError):
    pass


class OutcomeUnknown(Exception):
    pass


def _registries(hass):
    from homeassistant.helpers import entity_registry, device_registry
    return entity_registry.async_get(hass), device_registry.async_get(hass)


def _entry(registries, row, phase):
    entity, device = registries
    value = row[phase]
    result = (entity.async_get(value['entity_id']) if row['kind'] == 'entity'
              else device.async_get(row['identity']))
    if result is None or result.id != row['identity']:
        raise Refused('identity_changed')
    current = ({'entity_id': result.entity_id, 'name': result.name}
               if row['kind'] == 'entity' else {'name_by_user': result.name_by_user})
    if current != value:
        raise Refused('registry_changed')
    return result


def _check(registries, plan, completed, guard):
    guard()
    entity, _ = registries
    for index, row in enumerate(plan):
        phase = 'after' if index < completed else 'before'
        _entry(registries, row, phase)
        if phase == 'before' and row['kind'] == 'entity':
            target = row['after']['entity_id']
            if target != row['before']['entity_id'] and entity.async_get(target) is not None:
                raise Refused('target_occupied')
    guard()


def _observation(registries, plan, guard):
    guard()
    for row in plan:
        _entry(registries, row, 'after')
    guard()
    return [{'kind': row['kind'], 'identity': row['identity'], 'value': row['after']}
            for row in plan]


def _plan(registries, mapping, names, devices, guard):
    entity, device = registries
    view = preview(entity, device, mapping, names, devices, guard)
    plan = []
    for old in sorted(set(mapping) | set(names)):
        row = entity.async_get(old)
        if row is None or type(row.id) is not str or not row.id:
            raise Refused('identity_missing')
        before = {'entity_id': old, 'name': row.name}
        after = {'entity_id': mapping.get(old, old), 'name': names.get(old, row.name)}
        plan.append({'kind': 'entity', 'identity': row.id, 'before': before, 'after': after})
    for identity, name in sorted(devices.items()):
        row = device.async_get(identity)
        if row is None or row.id != identity:
            raise Refused('identity_missing')
        plan.append({'kind': 'device', 'identity': identity,
                     'before': {'name_by_user': row.name_by_user}, 'after': {'name_by_user': name}})
    _check(registries, plan, 0, guard)
    return view, plan


async def prepare(hass, runtime, mapping, names, devices, actor, version, guard, refresh):
    async with runtime.operation_lock:
        await refresh()
        guard()
        if not runtime.unqualified_ready or await runtime.journal.active():
            raise Refused('unresolved_operation')
        records = await runtime.unqualified_journal.all()
        guard()
        if any(row['state'] != 'applied' for row in records.values()):
            raise Refused('unresolved_operation')
        regs = _registries(hass)
        view, plan = _plan(regs, mapping, names, devices, guard)
        return _retain(hass, runtime, view, plan, actor, version, None)


def _retain(hass, runtime, view, plan, actor, version, reverse_of):
    runtime.unqualified_reviews = {key: row for key, row in runtime.unqualified_reviews.items()
                                   if row[4] > hass.loop.time() and row[0] != actor}
    if len(runtime.unqualified_reviews) >= 1000:
        raise Refused('review_limit')
    operation = 'limited-' + uuid.uuid4().hex
    digest = fingerprint(actor, version, plan, reverse_of)
    runtime.unqualified_reviews[operation] = (actor, version, plan, digest, hass.loop.time() + 900, reverse_of)
    view.update({'mode': 'unqualified_registry', 'apply_available': True,
                 'confirmation_required': True, 'operation_id': operation,
                 'fingerprint': digest, 'reason': 'unqualified_core_dependencies_skipped'})
    if reverse_of is not None:
        view['reverse_of'] = reverse_of
    return view


def _reverse_view(plan):
    changes = []
    for row in plan:
        before, after = row['before'], row['after']
        target = ({'entity_id': before['entity_id']} if row['kind'] == 'entity'
                  else {'device_id': row['identity']})
        fields = {key: {'before': before[key], 'after': after[key]}
                  for key in before if before[key] != after[key]}
        changes.append({**target, 'fields': fields})
    return {'entity_count': sum(row['kind'] == 'entity' for row in plan),
            'device_count': sum(row['kind'] == 'device' for row in plan),
            'changes': changes, 'migration_ready': False, 'family_complete': False,
            'dependencies': {'coverage': [{'source': family, 'status': 'NOT_PERFORMED',
                'reason': 'unqualified_core_dependency_rewrite_skipped', 'blockers': []}
                for family in ('yaml', 'powercalc', 'energy', 'recorder')]}}


async def prepare_reverse(hass, runtime, original_id, original_fingerprint, actor, version, guard, refresh):
    async with runtime.operation_lock:
        await refresh()
        guard()
        if not runtime.unqualified_ready or await runtime.journal.active():
            raise Refused('unresolved_operation')
        records = await runtime.unqualified_journal.all()
        guard()
        original = records.get(original_id)
        if (original is None or original['state'] != 'applied'
                or original['fingerprint'] != original_fingerprint or 'reverse_of' in original
                or any(row['state'] != 'applied' or row.get('reverse_of') == original_id
                       for row in records.values())):
            raise Refused('reverse_unavailable')
        plan = reverse_plan(original['plan'])
        _check(_registries(hass), plan, 0, guard)
        return _retain(hass, runtime, _reverse_view(plan), plan, actor, version, original_id)



async def apply(hass, runtime, operation, digest, actor, version, confirmed, guard, refresh):
    async with runtime.operation_lock:
        await refresh()
        guard()
        review = runtime.unqualified_reviews.get(operation)
        if (not confirmed or review is None or review[0] != actor or review[1] != version
                or review[3] != digest or review[4] <= hass.loop.time()
                or not runtime.unqualified_ready):
            raise Refused('review_unavailable')
        runtime.unqualified_reviews.pop(operation)
        if await runtime.journal.active():
            raise Refused('unresolved_operation')
        guard()
        plan = review[2]
        regs = _registries(hass)
        _check(regs, plan, 0, guard)
        await runtime.unqualified_journal.create_intent(operation, actor, version, plan, digest, reverse_of=review[5])
        guard()
        # The durable intent may already exist even if this await fails. Never
        # retry it: subsequent requests have no retained review and are blocked.
        try:
            for index, row in enumerate(plan):
                _check(regs, plan, index, guard)
                if row['kind'] == 'entity':
                    before, after = row['before'], row['after']
                    kwargs = {'name': after['name']}
                    if before['entity_id'] != after['entity_id']:
                        kwargs['new_entity_id'] = after['entity_id']
                    regs[0].async_update_entity(before['entity_id'], **kwargs)
                else:
                    regs[1].async_update_device(row['identity'], name_by_user=row['after']['name_by_user'])
            observed = _observation(regs, plan, guard)
        except Exception:
            # Even a native exception may follow an effect. This terminal UNKNOWN
            # is durable and blocks any subsequent operation, including after reload.
            await runtime.unqualified_journal.record_live_observation(operation, [])
            raise OutcomeUnknown('registry_outcome_unknown') from None
        state = await runtime.unqualified_journal.record_live_observation(operation, observed)
        guard()
        return {'operation_id': operation, 'fingerprint': digest, 'state': state,
                'reverse_of': review[5], 'mode': 'unqualified_registry', 'migration_ready': False, 'family_complete': False,
                'dependencies': {'coverage': [{'source': family, 'status': 'NOT_PERFORMED',
                    'reason': 'unqualified_core_dependency_rewrite_skipped', 'blockers': []}
                    for family in ('yaml', 'powercalc', 'energy', 'recorder')]}}


async def verify_started(hass, runtime):
    """Check only intents from a previous HA instance, using public API reads."""
    async with runtime.operation_lock:
        journal = runtime.unqualified_journal
        records = await journal.all()
        for operation in tuple(journal.restart_candidates):
            row = records[operation]
            try:
                observed = _observation(_registries(hass), row['plan'], lambda: None)
            except Exception:
                observed = []
            await journal.verify_after_restart(operation, observed)
        runtime.unqualified_ready = True
