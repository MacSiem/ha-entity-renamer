"""Read-only native name observation for supported pinned HA versions.

Capture under the coordinator lock before mutation. The serialized baseline is
part of the immutable server preparation, allowing read-only crash recovery.
No synthetic states, forced state writes, or cached friendly-name calculation.
"""
from __future__ import annotations

import json
import hashlib
from pathlib import Path

from .helper_observers import require, registry_identity
from .helper_native import read_entry

_CORE_12_BETAS = ('2026.12.0b2', '2026.12.0b3', '2026.12.3')


def _core11_name_rewrite_unchanged(row, change, strip):
    if row.compat_name is not None:
        return False
    if change.kind != 'device' or row.has_entity_name:
        return True
    if row.name is None and row.original_name_unprefixed is not None:
        return False
    return all(strip(row.original_name, image.get('name_by_user') or image.get('name'))
               == row.original_name_unprefixed for image in (change.before, change.after))


def _device_info_fields(info):
    """Return the set fields of an entity's device info as a plain dict, or None.

    Core up to 2026.10 returns a TypedDict (a plain dict). Core 2026.11+ returns
    the DeviceInfo dataclass; its as_dict() lists the set fields and, unlike the
    mapping compatibility layer, reports no deprecated use. ChildDeviceInfo and
    any other mapping are not a device Core re-creates the same way, so they
    yield None and the caller refuses.
    """
    if type(info) is dict:
        return info
    if info is None:
        return None
    from homeassistant.helpers import device_registry as dr
    native = getattr(dr, 'DeviceInfo', None)
    if not (isinstance(native, type) and type(info) is native
            and callable(getattr(native, 'as_dict', None))):
        return None
    fields = info.as_dict()
    return fields if type(fields) is dict else None


def _device_has_config_entry(device, entry_id):
    """Use Core's singular association while preserving composite membership."""
    from .core_profile import __version__
    if __version__ in ('2026.11.0', '2026.11.1', '2026.12.0b3', '2026.12.3') + _CORE_12_BETAS:
        # A restored composite is a native, synthesized union of split devices.
        # Its public compatibility property still exposes every association.
        if device.is_composite_device:
            return entry_id in device.config_entries
        return device.config_entry_id == entry_id
    return entry_id in device.config_entries


def _selected_rows(io, kind, identities):
    """Read only the native storage fragments required by this observation."""
    reader = getattr(io, 'row', None)
    if reader is not None:
        return {identity: reader(kind, identity) for identity in identities}
    key = 'entities' if kind == 'entity' else 'devices'
    return {row['id']: row for row in io.document(kind)[key] if row['id'] in identities}


class NativeNameObserver:
    def __init__(self, io):
        self.io, self.hass = io, io.hass
        self._b2_proof = None

    def _check_b2(self):
        import homeassistant
        from homeassistant.config_entries import ConfigEntries
        from homeassistant.helpers import device_registry as dr, entity_registry as er, entity_platform as ep
        from homeassistant.helpers.entity import Entity
        from .native_unload_code_proof import prove_methods, unchanged
        pins = {
            'helpers/entity.py': '95ec598d5e7a83a45896e9aa7748bfa50893801d06d2e74ca9b95da7a2bd9fba',
            'helpers/entity_platform.py': '54de3720b12213c52f6420fd0864406eedd97505390aba2cb643275998bb6eeb',
            'helpers/entity_registry.py': '67b3f80be09db891ec4fa24b531d5cf68f8a7baac0a3c9eebacd4f268b8ddc1b',
            'helpers/device_registry.py': '526e6c3be4b82ba7ee229df51ebe3ea7d521f70cafdbf9a4ed00cfaf42ed3c75',
            'helpers/event.py': '35a453cdc015a58ce9e49f2dec4da042babd261930a758eac97a7c2138ba0960',
            'config_entries.py': '7b8886fb2d1f6b18040f24a249cb24a7a97a73d1962055b8f07501d7011e412e',
        }
        root = Path(homeassistant.__file__).resolve().parent
        refs = [(er, 'async_entries_for_device'), (er, 'async_get_legacy_friendly_name'),
                (er, '_async_strip_prefix_from_entity_name'), (ep, 'async_get_platforms'),
                (dr.DeviceRegistry, 'async_get_device'), (ConfigEntries, 'async_get_entry'),
                (Entity, '_async_device_registry_updated')]
        try:
            if any(hashlib.sha256((root / path).read_bytes()).hexdigest() != digest
                   for path, digest in pins.items()):
                raise ValueError('source_changed')
            self.io._check_b2_proof()
            if self._b2_proof is None:
                methods, codes = prove_methods(root, pins, refs)
                self._b2_proof = (refs, methods, codes)
            else:
                unchanged(*self._b2_proof)
        except (ValueError, AttributeError, OSError, TypeError):
            require(False, 'name_native_source_unverified')

    def _version(self):
        from .core_profile import __version__
        require(__version__ in ('2025.6.0', '2026.10.2', '2026.10.4', '2026.11.0', '2026.11.1', '2026.12.0b3', '2026.12.3') + _CORE_12_BETAS,
                'name_ha_version_unsupported')
        if __version__ in _CORE_12_BETAS:
            self._check_b2()
        return __version__

    def _rows(self, change):
        from homeassistant.helpers import entity_registry as er
        registry = er.async_get(self.hass)
        if change.kind == 'device':
            return er.async_entries_for_device(registry, change.identity,
                                               include_disabled_entities=True)
        # A combined ID/name update retains this immutable native UUID. The
        # original ID can legitimately be absent after the single native call.
        rows = [row for entity_id in {change.before['entity_id'], change.after['entity_id']}
                if (row := registry.async_get(entity_id)) is not None]
        require(len(rows) == 1 and rows[0].id == change.identity, 'name_entity_missing')
        return rows

    def _object(self, row):
        from homeassistant.helpers import entity_platform as ep
        candidates = [entity for platform in ep.async_get_platforms(self.hass, row.platform)
                      for entity in platform.entities.values()
                      if entity.entity_id == row.entity_id
                      or (entity.registry_entry is not None
                          and entity.registry_entry.id == row.id)]
        require(len(candidates) <= 1, 'name_platform_binding_ambiguous')
        return candidates[0] if candidates else None

    def _entry(self, row):
        if row.config_entry_id is None:
            return None
        entry = self.hass.config_entries.async_get_entry(row.config_entry_id)
        require(entry is not None and entry.state.value in ('loaded', 'not_loaded'),
                'name_entry_missing_or_unsettled')
        from .native_registry import revision
        return {'snapshot_revision': revision(read_entry(self.hass, row.config_entry_id)),
                'state': entry.state.value}

    def _sample(self, row, *, loaded_restored=False):
        entity, state, entry = self._object(row), self.hass.states.get(row.entity_id), self._entry(row)
        active = entity is not None
        if not active:
            require(state is None or (entry is not None and (entry['state'] == 'not_loaded'
                    or loaded_restored and entry['state'] == 'loaded')
                    and row.disabled_by in (None, 'config_entry')
                    and state.state == 'unavailable' and state.attributes.get('restored') is True),
                    'name_inactive_state_present')
            require(row.disabled_by is not None or (entry is not None and
                    (entry['state'] == 'not_loaded' or loaded_restored
                     and entry['state'] == 'loaded' and state is not None)),
                    'name_unexplained_runtime_absence')
        else:
            require(row.disabled_by is None and (entry is None or entry['state'] == 'loaded'),
                    'name_active_lifecycle_mismatch')
            require(state is not None and state.state not in ('unknown', 'unavailable'),
                    'name_live_state_unavailable')
            require(entity.hass is self.hass and entity.entity_id == row.entity_id
                    and entity.registry_entry is row and entity.unique_id == row.unique_id,
                    'name_native_object_registry_mismatch')
        return entity, state, entry, active

    def verify_readd_device(self, change):
        """Refuse an ID move if native re-add cannot preserve its device row."""
        from homeassistant.helpers import device_registry as dr, entity_registry as er
        from .helper_observers import require
        row = er.async_get(self.hass).async_get(change.before['entity_id'])
        if row is None:
            row = er.async_get(self.hass).async_get(change.after['entity_id'])
        require(row is not None and row.id == change.identity, 'readd_entity_missing')
        if row.device_id is None:
            return
        entity = self._object(row)
        if change.runtime_before_json:
            saved = json.loads(change.runtime_before_json)['entities'][row.id]
            if not saved['active']:
                require(entity is None, 'readd_inactive_object_appeared')
        if entity is None and row.disabled_by is not None:
            return
        if entity is None and self._loaded_restored(change):
            _, state, entry, active = self._sample(row, loaded_restored=True)
            device = dr.async_get(self.hass).async_get(row.device_id)
            require(not active and state is not None and entry is not None
                    and entry['state'] == 'loaded' and device is not None
                    and _device_has_config_entry(device, row.config_entry_id),
                    'readd_restored_device_unverified')
            return
        require(entity is not None, 'readd_device_runtime_missing')
        platform = entity.platform
        entry = getattr(platform, 'config_entry', None)
        info = _device_info_fields(entity.device_info)
        require(entry is not None and entry.entry_id == row.config_entry_id
                and info is not None, 'readd_device_info_missing')
        # suggested_area and via_device are checked below against the registry
        # rules of every supported Core; translation_key/translation_placeholders
        # stay refused, as re-add rewrites the device name from the translation cache.
        allowed = {'identifiers', 'connections', 'name', 'manufacturer', 'model',
                   'model_id', 'hw_version', 'sw_version', 'serial_number',
                   'configuration_url', 'entry_type', 'suggested_area', 'via_device',
                   'via_device_id'}
        require(set(info) <= allowed
                and not {'via_device', 'via_device_id'} <= set(info),
                'readd_device_info_unsupported')
        identifiers, connections = info.get('identifiers', set()), info.get('connections', set())
        require(type(identifiers) is set and type(connections) is set
                and bool(identifiers or connections), 'readd_device_identity_missing')
        registry = dr.async_get(self.hass)
        device = registry.async_get(row.device_id)
        if hasattr(registry, 'async_get_devices'):
            # Core 2026.10+: identifiers are unique only within a config entry.
            # Membership follows _device_has_config_entry, so composites keep their rule.
            matches = [candidate for candidate in registry.async_get_devices(
                           identifiers=identifiers, connections=connections)
                       if _device_has_config_entry(candidate, entry.entry_id)]
            found = matches[0] if len(matches) == 1 else None
        else:
            found = registry.async_get_device(identifiers=identifiers, connections=connections)
        require(device is not None and found is device
                and identifiers <= device.identifiers and connections <= device.connections
                and _device_has_config_entry(device, entry.entry_id),
                'readd_device_identity_changed')
        if 'suggested_area' in info:
            # Core 2025.6 assigns the suggested area to an existing device that has
            # no area; Core 2026.10+ uses it only for a new device.
            area = info['suggested_area']
            require(area is None or type(area) is str, 'readd_device_info_unsupported')
            require(not area or device.area_id is not None, 'readd_device_area_unverified')
        if 'via_device' in info:
            via = info['via_device']
            if via is None:
                require(device.via_device_id is None, 'readd_device_via_changed')
            else:
                require(type(via) is tuple and len(via) == 2
                        and all(type(part) is str for part in via),
                        'readd_device_info_unsupported')
                # Each Core resolves the identifier with its own preference order;
                # a single registered match is the same device under all of them.
                if hasattr(registry, 'async_get_devices'):
                    hits = list(registry.async_get_devices(identifiers={via}))
                else:
                    hit = registry.async_get_device(identifiers={via})
                    hits = [] if hit is None else [hit]
                require(len(hits) == 1 and hits[0].id != device.id
                        and device.via_device_id == hits[0].id, 'readd_device_via_changed')
        for key in set(info) - {'identifiers', 'connections', 'suggested_area', 'via_device'}:
            require(hasattr(device, key) and getattr(device, key) == info[key],
                    'readd_device_metadata_changed')

    def _loaded_restored(self, change):
        # Core 11's registry restore listener moves the native placeholder on
        # ID updates. Do not extend name-only/device or other Core paths.
        return (self._version() in ('2026.11.0', '2026.11.1', '2026.12.0b3', '2026.12.3')
                and (change.kind == 'device' or (change.kind == 'entity' and bool(change.mapping)
                     and change.before.get('device_id') is not None
                     and change.before.get('name') != change.after.get('name'))))

    def _canonical_restored(self, row, state, *, friendly=True):
        """Check the exact Core 11 write_unavailable_state projection first."""
        from homeassistant.helpers import device_registry as dr, entity_registry as er
        device = dr.async_get(self.hass).async_get(row.device_id) if row.device_id else None
        require(device is not None and _device_has_config_entry(device, row.config_entry_id),
                'name_restored_device_unverified')
        attrs = {'restored': True}
        if row.capabilities is not None:
            attrs.update(row.capabilities)
        for key, value in (('device_class', row.device_class or row.original_device_class),
                           ('icon', row.icon or row.original_icon),
                           ('supported_features', row.supported_features),
                           ('unit_of_measurement', row.unit_of_measurement)):
            if value is not None:
                attrs[key] = value
        if friendly:
            name = er.async_get_legacy_friendly_name(self.hass, row)
            if name:
                attrs['friendly_name'] = name
            actual = dict(state.attributes)
        else:
            attrs.pop('friendly_name', None)
            actual = {k: v for k, v in state.attributes.items() if k != 'friendly_name'}
        require(state.state == 'unavailable' and actual == attrs,
                'name_restored_native_attributes_changed')

    def preflight_restored_device(self, change):
        """Recheck loaded placeholders synchronously before the device write."""
        if change.kind != 'device' or not self._loaded_restored(change):
            return
        baseline = json.loads(change.runtime_before_json)
        for row in self._rows(change):
            saved = baseline['entities'][row.id]
            if saved['active'] or saved['entry'] is None or saved['entry']['state'] != 'loaded':
                continue
            if saved['inactive_state'] is None:
                continue
            _, state, entry, active = self._sample(row, loaded_restored=True)
            require(not active and state is not None and entry == saved['entry']
                    and {k: v for k, v in state.attributes.items() if k != 'friendly_name'}
                        == saved['inactive_attributes'], 'name_restored_source_changed')
            self._canonical_restored(row, state)

    def _device_subscription(self, entity, row):
        """Prove Core 2026 will deliver this device's name update to this entity."""
        from functools import partial
        from homeassistant.core import HassJob
        from homeassistant.helpers import event
        from homeassistant.helpers.entity import Entity
        from .helper_observers import require
        remove = getattr(entity, '_unsub_device_updates', None)
        require(type(remove) is partial and remove.func is event._remove_listener
                and len(remove.args) == 5, 'name_device_subscription_missing')
        hass, tracker, keys, job, callbacks = remove.args
        target = getattr(job, 'target', None)
        data = self.hass.data.get(event._KEYED_TRACK_DEVICE_REGISTRY_UPDATED.key)
        require(hass is self.hass and tracker is event._KEYED_TRACK_DEVICE_REGISTRY_UPDATED
                and keys == (row.device_id,) and type(job) is HassJob
                and getattr(target, '__self__', None) is entity
                and getattr(target, '__func__', None) is Entity._async_device_registry_updated
                and data is not None and data.callbacks is callbacks
                and sum(item is job for item in callbacks.get(row.device_id, ())) == 1,
                'name_device_subscription_unverified')

    def capture(self, change):
        version = self._version()
        rows = self._rows(change)
        # A device with no associated entities proves no runtime effect, not an
        # independently activated device. Fail closed instead of vacuous True.
        require(bool(rows), 'name_no_observable_entities')
        native_rows = _selected_rows(self.io, 'entity', {row.id for row in rows})
        baseline = {}
        device_ids = {row.device_id for row in rows if row.device_id is not None}
        devices = _selected_rows(self.io, 'device', device_ids)
        for row in rows:
            entity, state, entry, active = self._sample(row, loaded_restored=self._loaded_restored(change))
            if (not active and state is not None and entry is not None
                    and entry['state'] == 'loaded' and self._loaded_restored(change)):
                self._canonical_restored(row, state)
            if version in ('2026.11.0', '2026.11.1', '2026.12.0b3', '2026.12.3') + _CORE_12_BETAS:
                # Core 11 clears compat_name on an entity-name update and may
                # rewrite related entity fields in the device-name listener.
                # Until those side effects have their own receipts and inverse,
                # admit only rows whose exact native projections stay unchanged.
                from homeassistant.helpers.entity_registry import _async_strip_prefix_from_entity_name
                require(_core11_name_rewrite_unchanged(row, change, _async_strip_prefix_from_entity_name),
                        'name_native_entity_side_effect_unsupported')
            if change.kind == 'device' and active and version in ('2026.10.2', '2026.10.4', '2026.11.0', '2026.11.1', '2026.12.0b3', '2026.12.3') + _CORE_12_BETAS:
                self._device_subscription(entity, row)
            native = native_rows[row.id]
            baseline[row.id] = {'row': native, 'identity': list(registry_identity(row)),
                                'entry': entry, 'active': active,
                                'inactive_state': (state.state if state is not None else None) if not active else None,
                                'inactive_attributes': ({k: v for k, v in state.attributes.items()
                                    if k != 'friendly_name'} if state is not None else None) if not active else None}
        payload = {'ha': version, 'entities': baseline,
                   'devices': devices}
        # Canonical JSON also detaches nested native preference mappings.
        return json.dumps(payload, sort_keys=True)

    def verify(self, change, target, *, expected_documents=None):
        from homeassistant.helpers import device_registry as dr, entity_registry as er
        from homeassistant.helpers.typing import UNDEFINED
        from .native_registry import _content

        version = self._version()
        require(bool(change.runtime_before_json), 'name_runtime_baseline_missing')
        baseline = json.loads(change.runtime_before_json)
        require(baseline['ha'] == version, 'name_runtime_version_drift')
        # Trusted caller may supply ORIGINAL baseline + durable accepted own
        # registry deltas. Only related registry rows use those expectations;
        # runtime lifecycle/preferences/state remain pinned to original capture.
        # A fresh live document or result overlay is never a valid provider.
        expected_entities = expected_devices = None
        if expected_documents is not None:
            expected_entities = {row['id']: row for row in
                expected_documents['core.entity_registry']['data']['entities']}
            expected_devices = {row['id']: row for row in
                expected_documents['core.device_registry']['data']['devices']}
        rows = self._rows(change)
        require(bool(rows) and {row.id for row in rows} == set(baseline['entities']),
                'name_entity_membership_changed')
        native_rows = _selected_rows(self.io, 'entity', {row.id for row in rows})
        device_rows = _selected_rows(self.io, 'device', set(baseline['devices']))
        for identity, original in baseline['devices'].items():
            expected = (target if change.kind == 'device' and identity == change.identity
                        else expected_devices.get(identity) if expected_devices is not None else original)
            require(identity in device_rows and _content(device_rows[identity]) == _content(expected),
                    'name_related_device_drift')
        for row in rows:
            saved = baseline['entities'][row.id]
            expected = (target if change.kind == 'entity' else
                        expected_entities.get(row.id) if expected_entities is not None else saved['row'])
            require(_content(native_rows[row.id]) == _content(expected)
                    and list(registry_identity(row)) == saved['identity'],
                    'name_entity_identity_or_preferences_changed')
            entity, state, entry, active = self._sample(row, loaded_restored=self._loaded_restored(change))
            expected_entry = saved['entry']
            if expected_documents is not None and expected_entry is not None:
                # This full image is reconstructed from ORIGINAL and completed
                # receipts, never from the live ConfigEntry being checked.
                from .native_config_transition import _projection
                from .native_registry import revision
                entries = expected_documents['core.config_entries']['data']['entries']
                matched = [item for item in entries if item.get('entry_id') == row.config_entry_id]
                require(len(matched) == 1, 'name_accepted_entry_missing')
                expected_entry = {'snapshot_revision': revision(_projection(matched[0])),
                                  'state': saved['entry']['state']}
            require(entry == expected_entry and active is saved['active'], 'name_lifecycle_or_preferences_changed')
            if not active:
                require((state.state if state is not None else None) == saved['inactive_state']
                        and ({k: v for k, v in state.attributes.items() if k != 'friendly_name'}
                             if state is not None else None) == saved['inactive_attributes'],
                        'name_inactive_state_or_attributes_changed')
                if state is not None:
                    friendly = (er.async_get_legacy_friendly_name(self.hass, row)
                                if version in ('2026.10.2', '2026.10.4', '2026.11.0', '2026.11.1', '2026.12.0b3', '2026.12.3') + _CORE_12_BETAS else row.name or row.original_name)
                    require(state.attributes.get('friendly_name') == (friendly if friendly else None),
                            'name_inactive_friendly_name_stale')
                continue
            if change.kind == 'device' and version in ('2026.10.2', '2026.10.4', '2026.11.0', '2026.11.1', '2026.12.0b3', '2026.12.3') + _CORE_12_BETAS:
                self._device_subscription(entity, row)
            if row.device_id and entity.has_entity_name:
                require(entity.device_entry is dr.async_get(self.hass).async_get(row.device_id),
                        'name_native_device_binding_stale')
            original = entity.name
            if original is UNDEFINED:
                original = None
            if version in ('2026.10.2', '2026.10.4', '2026.11.0', '2026.11.1', '2026.12.0b3', '2026.12.3') + _CORE_12_BETAS:
                friendly = er.async_get_legacy_friendly_name(self.hass, row, original_name=original)
                expected_friendly = friendly if friendly else None
            else:
                friendly = original
                if entity.has_entity_name and entity.device_entry is not None:
                    device = entity.device_entry
                    device_name = device.name_by_user or device.name
                    if original is None and entity.use_device_name:
                        friendly = device_name
                    elif device_name:
                        friendly = f'{device_name} {original}'
                expected_friendly = row.name or friendly
            require(state.attributes.get('friendly_name') == expected_friendly,
                    'name_live_friendly_name_stale')
        return True
