"""Read-only registry preview on an unqualified Core, never a write capability."""


class PreviewRefused(ValueError):
    """The live registry selection cannot be reviewed."""


def preview(entity_registry, device_registry, mapping, names, devices, guard):
    """Observe public registry entries synchronously; do not retain a transaction.

    This is deliberately separate from the qualified transaction machinery: a
    borrowed Core profile cannot certify native storage schemas or inverse IO.
    """
    guard()
    changes = []
    targets = list(mapping.values())
    if len(set(targets)) != len(targets) or set(mapping) & set(targets):
        raise PreviewRefused('registry_target_collision')
    for old in sorted(set(mapping) | set(names)):
        entry = entity_registry.async_get(old)
        if entry is None or entry.entity_id != old:
            raise PreviewRefused('registry_source_missing')
        target = mapping.get(old, old)
        if target != old and entity_registry.async_get(target) is not None:
            raise PreviewRefused('registry_target_collision')
        fields = {}
        if target != old:
            fields['entity_id'] = {'before': old, 'after': target}
        if old in names and entry.name != names[old]:
            fields['name'] = {'before': entry.name, 'after': names[old]}
        if not fields:
            raise PreviewRefused('registry_unchanged')
        changes.append({'entity_id': old, 'fields': fields})
    for identity, name in sorted(devices.items()):
        entry = device_registry.async_get(identity)
        if entry is None or entry.id != identity:
            raise PreviewRefused('registry_source_missing')
        if entry.name_by_user == name:
            raise PreviewRefused('registry_unchanged')
        changes.append({'device_id': identity, 'fields': {
            'name_by_user': {'before': entry.name_by_user, 'after': name}}})
    guard()
    return {
        'mode': 'unqualified_registry_preview',
        'apply_available': False,
        'reason': 'unqualified_core_registry_write_unavailable',
        'entity_count': len(set(mapping) | set(names)),
        'device_count': len(devices),
        'changes': changes,
        'dependencies': {'coverage': [{
            'source': family, 'status': 'NOT_PERFORMED',
            'reason': 'unqualified_core_dependency_rewrite_skipped', 'blockers': [],
        } for family in ('yaml', 'powercalc', 'energy', 'recorder')]},
        'migration_ready': False, 'family_complete': False,
    }
