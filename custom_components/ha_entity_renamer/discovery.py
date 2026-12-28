"""Server-owned, read-only dependency capture and conflict preview.

Inventory completeness and semantic/runtime support are distinct. Detached
captures are preview evidence, never mutation authority or recovery baselines.
Only this backend chooses roots, native readers and resource identities.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass, fields, is_dataclass
import hashlib
import json
import logging
import os
import uuid

from .manifest import bind_registry, parse_manifest

FAMILIES = ('entity_registry', 'device_registry', 'automation', 'script',
            'dashboard', 'template', 'energy', 'powercalc', 'history',
            'statistics', 'external', 'config_entries', 'yaml_sources')


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'),
                      ensure_ascii=True, allow_nan=False).encode()


def _sha(value):
    return hashlib.sha256(value).hexdigest()


def _plain(value):
    """Thaw only detached server snapshots, including immutable native trees."""
    if is_dataclass(value) and not isinstance(value, type):
        return {field.name: _plain(getattr(value, field.name)) for field in fields(value)}
    if isinstance(value, Mapping):
        return {key: _plain(child) for key, child in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(child) for child in value]
    if value is None or type(value) in (str, int, float, bool):
        return value
    raise ValueError('discovery_snapshot_type')


@dataclass(frozen=True)
class Family:
    name: str
    status: str
    reason: str
    payload_json: bytes | None
    rows: tuple[tuple[str, str, str], ...]
    blockers: tuple[str, ...] = ()

    @property
    def revision(self):
        return None if self.payload_json is None else _sha(self.payload_json)


def _family(name, payload, rows, *, blockers=()):
    rows = tuple(sorted(rows))
    if (name not in FAMILIES or len({r[0] for r in rows}) != len(rows)
            or len({r[1] for r in rows}) != len(rows)):
        raise ValueError('discovery_ambiguous_identity')
    return Family(name, 'COMPLETE', '', _json(payload), rows,
                  tuple(sorted(set(blockers))))


def _unknown(name, reason, *, denied=False):
    return Family(name, 'DENIED' if denied else 'UNKNOWN', reason, None, ())


@dataclass(frozen=True)
class DiscoveryCapture:
    capture_id: str
    version: str
    proposal_json: bytes
    bound_manifest_json: bytes | None
    families: tuple[Family, ...]
    conflicts: tuple[str, ...]

    @property
    def digest(self):
        return _sha(_json([self.version, _sha(self.proposal_json),
            None if self.bound_manifest_json is None else _sha(self.bound_manifest_json),
            [[f.name, f.status, f.reason, f.revision, f.rows, f.blockers]
             for f in self.families], self.conflicts]))

    def summary(self):
        # No local identifiers, YAML, ConfigEntry options/data, paths or secrets.
        return {'capture_id': self.capture_id, 'digest': self.digest,
            'version': self.version, 'migration_ready': False,
            'families': [{'family': f.name, 'status': f.status,
                'reason': f.reason, 'count': len(f.rows) if f.status == 'COMPLETE' else None,
                'revision': f.revision, 'blockers': list(f.blockers)} for f in self.families],
            'conflicts': list(self.conflicts)}


def compose_preview(capture):
    """The initial read-only composer; never manufactures Steps or permission."""
    if (type(capture) is not DiscoveryCapture
            or tuple(f.name for f in capture.families) != FAMILIES):
        raise ValueError('discovery_capture_invalid')
    result = capture.summary()
    manifest = parse_manifest(json.loads(capture.proposal_json))
    result['changes'] = {'entities': len(manifest.entities), 'devices': len(manifest.devices),
                         'statistics': len(manifest.statistics)}
    result['inventory_complete'] = all(f.status == 'COMPLETE' for f in capture.families)
    result['plan_supported'] = (result['inventory_complete'] and not capture.conflicts
                               and not any(f.blockers for f in capture.families))
    # Further preparation/lifecycle/full continuity gates remain mandatory.
    return result



def compose_import_preview(capture):
    """Add only rejected rows from the caller's own normalized proposal.

    No physical UUID, unrelated registry rows, YAML, names or private errors
    are returned. This is the same final read capture, not new authority.
    """
    from .manifest import registry_conflicts
    result = compose_preview(capture)
    families = {row.name: row for row in capture.families}
    result['registry_conflicts'] = None
    if any(families[name].status != 'COMPLETE'
           for name in ('entity_registry', 'device_registry')):
        return result
    manifest = parse_manifest(json.loads(capture.proposal_json))
    entities = json.loads(families['entity_registry'].payload_json)['document']['entities']
    devices = json.loads(families['device_registry'].payload_json)['document']['devices']
    rows = []
    for conflict in registry_conflicts(manifest, entities, devices):
        row = {'kind': conflict.kind, 'index': conflict.index, 'reason': conflict.reason}
        if conflict.kind == 'entity':
            row['entity_id'] = manifest.entities[conflict.index].old_id
        rows.append(row)
    result['registry_conflicts'] = rows
    return result


def _proposal(document):
    try:
        raw = _json(document)
        if len(raw) > 2_000_000:
            raise ValueError
        detached = json.loads(raw)
        if (type(detached) is not dict or set(detached) - {'entities', 'devices', 'statistics'}):
            raise ValueError
        manifest = parse_manifest(detached)
        if not manifest.entities and not manifest.devices:
            raise ValueError
        return raw, manifest
    except (TypeError, ValueError, RecursionError):
        raise ValueError('discovery_invalid_proposal') from None


def _native_families(observed):
    documents = {row.key: json.loads(row.manager_json) for row in observed.files}
    entities = documents['core.entity_registry']['entities']
    devices = documents['core.device_registry']['devices']
    entries = documents['core.config_entries']['entries']
    result = {}
    for family, key, rows, locator in (
            ('entity_registry', 'core.entity_registry', entities, 'entity_id'),
            ('device_registry', 'core.device_registry', devices, 'id'),
            ('config_entries', 'core.config_entries', entries, 'entry_id')):
        identity = 'entry_id' if family == 'config_entries' else 'id'
        file = next(row for row in observed.files if row.key == key)
        payload = {'document': documents[key], 'disk_sha256': _sha(file.raw),
                   'identity': file.identity, 'uid': file.uid, 'gid': file.gid}
        result[family] = _family(family, payload,
            [(row[locator], row[identity], _sha(_json(row))) for row in rows])
    # ConfigEntry domain classification is inventory only. Its real semantic
    # planners are read separately through helper_native, preserving all fields.
    for domain in ('template', 'powercalc'):
        rows = [row for row in entries if row['domain'] == domain]
        partial = _family(domain, rows,
            [(row['entry_id'], row['entry_id'], _sha(_json(row))) for row in rows])
        result[domain] = Family(domain, 'UNKNOWN', 'runtime_source_coverage_unverified',
                               partial.payload_json, partial.rows)
    return result, entities, devices


def _runtime_row_diagnostics(hass, domain, *, owned_automation=None):
    """Independent, twice-sampled native row proofs; never mutation authority."""
    from collections import Counter
    from .core_profile import __version__
    from homeassistant.helpers.entity_component import DATA_INSTANCES
    from .yaml_runtime_observer import NativeYAMLRuntimeReadback, _pending_native_work
    from .yaml_validation_worker import _fingerprint, _automation_key
    supported = (__version__ in ('2025.6.0', '2026.10.2', '2026.10.4', '2026.11.1', '2026.12.0b3', '2026.12.3')
                 or __version__ == '2026.11.0' and domain == 'script')
    if domain not in ('automation', 'script') or not supported or _pending_native_work(hass, (domain,)):
        raise ValueError('runtime_unsettled')
    component = hass.data.get(DATA_INSTANCES, {}).get(domain)
    if component is None:
        raise ValueError('native_component_unsettled')
    entities = tuple(component.entities)
    ids = Counter(getattr(entity, 'entity_id', None) for entity in entities)
    unique = Counter(_automation_key(entity.unique_id, entity.raw_config) if domain == 'automation'
                     else entity.unique_id for entity in entities)
    observer = NativeYAMLRuntimeReadback(hass, owned_automation=owned_automation)
    result = []
    for entity in entities:
        entity_id = getattr(entity, 'entity_id', None)
        uid = (_automation_key(entity.unique_id, entity.raw_config) if domain == 'automation'
               else entity.unique_id)
        if (type(entity_id) is not str or type(uid) is not str or not uid
                or ids[entity_id] != 1 or unique[uid] != 1):
            result.append((entity_id, 'UNKNOWN', 'native_identity_ambiguous'))
            continue
        try:
            first, first_identity = observer._projection(domain, only_entity=entity)
            second, second_identity = observer._projection(domain, only_entity=entity)
            if (first_identity != second_identity or _fingerprint(first) != _fingerprint(second)
                    or _pending_native_work(hass, (domain,))):
                raise ValueError('runtime_row_changed')
            result.append((entity_id, 'COMPLETE', ''))
        except PermissionError:
            result.append((entity_id, 'DENIED', 'read_access_denied'))
        except (ValueError, KeyError, TypeError, AttributeError) as error:
            reasons = {'native_automation_condition_unavailable', 'native_automation_type',
                       'automation_listener_proof_unavailable', 'native_entity_missing',
                       'native_script_not_settled', 'native_script_service_owner',
                       'native_script_service_registry', 'native_script_type',
                       'native_dynamic_trigger_not_covered', 'native_dynamic_event_not_covered',
                       'native_trigger_platform_not_covered', 'native_state_duration_not_covered',
                       'native_trigger_count_changed', 'native_trigger_owner_changed',
                       'runtime_row_changed'}
            reason = str(error) if isinstance(error, ValueError) and str(error) in reasons else 'runtime_row_unverified'
            result.append((entity_id, 'UNKNOWN', reason))
    if (component is not hass.data.get(DATA_INSTANCES, {}).get(domain)
            or tuple(component.entities) != entities or _pending_native_work(hass, (domain,))):
        raise ValueError('runtime_census_changed')
    return tuple(sorted(result, key=lambda row: str(row[0])))


_PROJECTION_REASONS = frozenset({
    'runtime_unsettled', 'runtime_identity_ambiguous', 'native_component_unsettled',
    'native_automation_type', 'native_automation_condition_unavailable',
    'automation_listener_proof_unavailable', 'native_entity_missing',
    'native_script_not_settled', 'native_script_service_owner', 'native_script_service_registry',
    'native_script_type', 'native_dynamic_trigger_not_covered', 'native_dynamic_event_not_covered',
    'native_trigger_platform_not_covered', 'native_state_duration_not_covered',
    'native_trigger_count_changed', 'native_trigger_owner_changed',
    'native_automation_attach_incomplete', 'native_automation_trigger_enable_unverified',
    'native_automation_state_writer_changed', 'native_unload_code_required',
    'native_unload_code_path', 'native_unload_source_pin', 'native_unload_code_changed',
    'native_unload_binding_changed', 'native_unload_cache_wrapper_required',
    'native_trigger_function_changed', 'native_trigger_code_changed',
    'native_event_detach_changed', 'native_event_key_changed', 'native_event_registration_missing',
    'native_event_filter_not_covered', 'native_event_count_changed', 'native_event_filter_changed',
    'native_event_listener_changed', 'native_event_extra_registration', 'native_state_detach_changed',
    'native_state_keys_changed', 'native_state_registry_missing', 'native_state_dispatch_changed',
    'native_state_config_changed', 'native_state_match_changed', 'native_state_registration_missing',
    'native_state_extra_key', 'typed_owned_automation_graph_required', 'native_domain_not_covered',
    'native_diagnostic_entity_missing', 'native_identity_ambiguous',
})


def _log_projection_failure(domain, error):
    """Log only fixed codes and a trusted frame, never exception text or values."""
    import homeassistant
    name = type(error).__name__ if type(error) in (ValueError, KeyError, TypeError,
                                                    AttributeError, RuntimeError) else 'Other'
    reason = (error.args[0] if type(error) is ValueError and len(error.args) == 1
              and type(error.args[0]) is str and error.args[0] in _PROJECTION_REASONS else 'other')
    roots = (os.path.dirname(__file__) + os.sep, os.path.dirname(homeassistant.__file__) + os.sep)
    frame = error.__traceback__
    last = None
    while frame is not None:
        last = frame
        frame = frame.tb_next
    location, function, line = 'other', 'other', 0
    if last is not None:
        code = last.tb_frame.f_code
        if any(code.co_filename.startswith(root) for root in roots):
            location, function, line = os.path.basename(code.co_filename), code.co_name, last.tb_lineno
    logging.getLogger(__name__).warning('Native runtime projection refused: domain=%s type=%s reason=%s frame=%s:%s:%d',
                                       domain if domain in ('automation', 'script') else 'other',
                                       name, reason, location, function, line)


def _runtime_family(hass, domain, *, owned_automation=None, include_row_diagnostics=True):
    """Reuse exact native consumer projections without executing user actions."""
    from .core_profile import __version__
    from homeassistant.helpers.entity_component import DATA_INSTANCES
    from .yaml_runtime_observer import NativeYAMLRuntimeReadback, _pending_native_work
    from .yaml_validation_worker import _normal, _fingerprint, _automation_key
    try:
        if (__version__ not in ('2025.6.0', '2026.10.2', '2026.10.4')
                and (__version__ != '2026.11.0' or domain != 'script')
                and (__version__ not in ('2026.11.1', '2026.12.0b3', '2026.12.3') or domain not in ('automation', 'script'))):
            raise ValueError('runtime_unsettled')
        if _pending_native_work(hass, (domain,)):
            raise ValueError('runtime_unsettled')
        rows, identities = NativeYAMLRuntimeReadback(hass, owned_automation=owned_automation)._projection(domain)
        component = hass.data.get(DATA_INSTANCES, {}).get(domain)
        locators = {(_automation_key(entity.unique_id, entity.raw_config) if domain == 'automation'
                     else entity.unique_id): entity.entity_id for entity in component.entities}
        if (len(locators) != len(rows) or any(type(row[0]) is not str
                                            or row[0] not in locators for row in rows)):
            raise ValueError('runtime_identity_ambiguous')
        digest = _fingerprint(rows)
        family = _family(domain, {'scope': 'native_runtime_entities',
                                 'projection': _normal(rows)},
            [(locators[row[0]], row[0], _fingerprint(row)) for row in rows],
            blockers=('runtime_source_binding_unverified',))
        return family, (id(component), identities, digest)
    except PermissionError:
        return _unknown(domain, 'read_access_denied', denied=True), None
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        # Strict prepare admits only COMPLETE and discards these explanatory
        # rows. Do not repeat the expensive native proof for every row on the
        # event loop when the caller is already obliged to refuse UNKNOWN.
        if not include_row_diagnostics:
            _log_projection_failure(domain, error)
            return _unknown(domain, 'runtime_inventory_unavailable'), None
        try:
            diagnostics = _runtime_row_diagnostics(hass, domain, owned_automation=owned_automation)
        except (PermissionError, ValueError, KeyError, TypeError, AttributeError):
            return _unknown(domain, 'runtime_inventory_unavailable'), None
        # Preserve the UNKNOWN family and strict mutation fence. The detached
        # rows only explain which independent observations could be proven.
        return Family(domain, 'UNKNOWN', 'runtime_rows_partially_unverified',
                      _json({'row_diagnostics': diagnostics}), ()), None
    except RuntimeError as error:
        if not include_row_diagnostics:
            _log_projection_failure(domain, error)
        raise


def _consumer_family(name, outcome, mapping):
    if outcome.status != 'COMPLETE':
        return _unknown(name, outcome.reason, denied=outcome.status == 'DENIED')
    value = outcome.value
    blockers, rows = [], []
    if name == 'dashboard':
        from .dashboard_plan import plan_dashboard
        for snapshot in value.snapshots:
            row = _plain(snapshot)
            rows.append(('storage:' + _json(snapshot.dashboard.route).decode(),
                         snapshot.dashboard.key, _sha(_json(row))))
            if snapshot.config is not None:
                try:
                    blockers.extend(marker.code for marker in
                                    plan_dashboard(_plain(snapshot.config), mapping).markers)
                except (ValueError, TypeError, KeyError):
                    blockers.append('dashboard_semantics_unavailable')
        for source in value.yaml_sources:
            identity = 'yaml:' + _json(source.route).decode()
            rows.append((identity, identity, _sha(_json(_plain(source)))))
    elif name == 'energy':
        from .energy_plan import plan_energy
        rows.append(('energy', 'energy', value.revision))
        if value.value is not None:
            try:
                blockers.extend(marker.code for marker in
                                plan_energy(_plain(value.value), mapping).markers)
            except (ValueError, TypeError, KeyError):
                blockers.append('energy_semantics_unavailable')
    else:
        raise ValueError('discovery_consumer_family')
    return _family(name, _plain(value), rows, blockers=blockers)


def _scan_yaml(root, mapping, yaml_roots, owned_script_services):
    # Every discovery and final-fence pass uses the same native planner scope.
    from .yaml_plan import plan_yaml
    return plan_yaml(root, mapping, yaml_dashboards=yaml_roots,
                     owned_script_services=owned_script_services)


async def async_discover(hass, proposal, guard, *, _expected_yaml=None, _owned_script_services=(),
                         _settle_native=False, _on_native_settle=None, _consumer_guard=None):
    """Capture native sources and dependent families without any mutation API."""
    from .core_profile import __version__
    from .native_discovery_inputs import async_observe_discovery_inputs
    from .helper_native import inventory
    from .native_input_baseline import _drained
    from .recorder_guard import NativeRecorderGuard, prepare as recorder_preflight
    from .history_guard import NativeHistoryGuard
    from .native_discovery_consumers import async_observe_discovery_consumers
    from .powercalc_runtime_observer import (capture_powercalc_runtime,
                                            assert_powercalc_runtime_current)
    proposal_json, manifest = _proposal(proposal)
    mapping = {row.old_id: row.new_id for row in manifest.entities if row.old_id != row.new_id}
    if (type(_owned_script_services) is not tuple or len(_owned_script_services) > 1
            or any(type(value) is not str or not value.startswith('script.') or value not in mapping
                   for value in _owned_script_services)
            or (_owned_script_services and _expected_yaml is None)):
        raise ValueError('discovery_owned_script_scope_invalid')
    families = {name: _unknown(name, 'source_inventory_unavailable') for name in FAMILIES}
    conflicts, bound = [], None
    native = None
    powercalc = None
    powercalc_failure = None
    recorder = metadata = historical = yaml = None
    guard()
    try:
        powercalc = capture_powercalc_runtime(hass, guard=guard)
    except PermissionError:
        powercalc_failure = _unknown('powercalc', 'read_access_denied', denied=True)
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        powercalc_failure = _unknown('powercalc', 'powercalc_runtime_inventory_unavailable')
    try:
        native = (await async_observe_discovery_inputs(hass, guard=guard, settle=True,
                                                           on_settle=_on_native_settle)
                  if _settle_native else await async_observe_discovery_inputs(hass, guard=guard))
        guard()
        values, entities, devices = _native_families(native)
        families.update(values)
        try:
            bound = _json(asdict(bind_registry(manifest, entities, devices)))
        except ValueError:
            conflicts.append('registry_mapping_conflict')
        plans = inventory(hass, mapping)
        # Compare the full source and consumer sets before inventory markers
        # can describe ConfigEntries as complete (also disabled/unloaded rows).
        from .native_configentry_binding import bind_discovery_source_consumer
        bind_discovery_source_consumer(native, plans)
        # Preserve all ConfigEntry/subentry planner markers, including domains
        # outside the rename target and unchanged consumers.
        markers = tuple(marker.code for plan in plans for marker in plan.markers)
        current = families['config_entries']
        families['config_entries'] = Family(current.name, current.status, current.reason,
            current.payload_json, current.rows, tuple(sorted(set(markers))))
    except PermissionError:
        bound = None
        for name in ('entity_registry', 'device_registry', 'config_entries', 'template', 'powercalc'):
            families[name] = _unknown(name, 'read_access_denied', denied=True)
    except (ValueError, OSError, KeyError, TypeError) as error:
        from .native_discovery_inputs import DiscoveryNativeWritePending
        if _settle_native and isinstance(error, DiscoveryNativeWritePending):
            raise
        bound = None
        for name in ('entity_registry', 'device_registry', 'config_entries', 'template', 'powercalc'):
            families[name] = _unknown(name, 'native_input_unavailable')
    guard()
    consumers = await async_observe_discovery_consumers(hass, guard=_consumer_guard or guard)
    guard()
    for name in ('dashboard', 'energy'):
        families[name] = _consumer_family(name, getattr(consumers, name), mapping)
    yaml_roots = (tuple(sorted({row.filename for row in consumers.dashboard.value.yaml_sources}))
                  if consumers.dashboard.status == 'COMPLETE' else ())
    runtime_tokens = {}
    for domain in ('automation', 'script'):
        families[domain], runtime_tokens[domain] = _runtime_family(hass, domain)
    # Runtime-known dashboard roots come from registered native managers.
    try:
        yaml = await _drained(hass.async_add_executor_job,
            lambda: _scan_yaml(hass.config.config_dir, mapping, yaml_roots, _owned_script_services))
        guard()
        if _expected_yaml is not None and yaml != _expected_yaml:
            conflicts.append('source_changed_during_capture')
            raise ValueError('prepared_yaml_graph_changed')
        payload = {'files': [asdict(row) for row in yaml.files],
                   'directories': [asdict(row) for row in yaml.directories],
                   'edges': [asdict(row) for row in yaml.edges]}
        families['yaml_sources'] = _family('yaml_sources', payload,
            [(row.path, row.path, row.sha256) for row in yaml.files],
            blockers=tuple(issue.code for issue in yaml.issues) +
                     ('runtime_source_coverage_unverified',))
        if consumers.dashboard.status == 'COMPLETE':
            files = {row.path: row for row in yaml.files}
            for source in consumers.dashboard.value.yaml_sources:
                file = files.get(source.filename)
                if (file is None or file.sha256 != source.sha256
                        or (file.device, file.inode) != source.file_identity[:2]):
                    raise ValueError('yaml_dashboard_source_changed')
        from .yaml_plan import verify_plan_sources
        yaml_unchanged = await _drained(hass.async_add_executor_job,
            lambda: verify_plan_sources(hass.config.config_dir, yaml))
        guard()
        if not yaml_unchanged:
            families['yaml_sources'] = _unknown('yaml_sources', 'source_changed_during_capture')
    except PermissionError:
        families['yaml_sources'] = _unknown('yaml_sources', 'read_access_denied', denied=True)
    except (ValueError, OSError):
        families['yaml_sources'] = _unknown('yaml_sources', 'yaml_graph_unavailable')
    guard()
    try:
        recorder = NativeRecorderGuard(hass)
        history = NativeHistoryGuard(recorder)
        metadata = await recorder.snapshot(mapping)
        guard()
        recorder_preflight(mapping, metadata)
        historical = await history.capture(mapping)
        guard()
        fresh_metadata = await recorder.snapshot(mapping)
        guard()
        unchanged = await history.verify(historical)
        guard()
        if fresh_metadata != metadata or unchanged is not True:
            raise ValueError('history_changed')
        # This is explicitly the mapping's old+new metadata scope, not a claim
        # to enumerate every Recorder series in the installation.
        scope = sorted(set(mapping) | set(mapping.values()))
        for name, section, stable_key in (
                ('history', 'states', 'metadata_id'),
                ('statistics', 'statistics', 'id')):
            rows = metadata[section]
            families[name] = _family(name,
                {'scope_entity_ids': scope, 'metadata': rows,
                 'history_snapshot': historical},
                [(source, section + ':' + str(row[stable_key]), _sha(_json(row)))
                 for source, row in rows.items()])
    except PermissionError:
        for name in ('history', 'statistics'):
            families[name] = _unknown(name, 'read_access_denied', denied=True)
    except (ValueError, OSError, KeyError, TypeError, RuntimeError):
        for name in ('history', 'statistics'):
            families[name] = _unknown(name, 'recorder_scope_unavailable')
    guard()
    final_consumers = await async_observe_discovery_consumers(hass, guard=_consumer_guard or guard)
    guard()
    for name in ('dashboard', 'energy'):
        first, final = getattr(consumers, name), getattr(final_consumers, name)
        if first.status == 'COMPLETE' and final != first:
            families[name] = (_consumer_family(name, final, mapping)
                if final.status != 'COMPLETE' else _unknown(name, 'source_changed_during_capture'))
            conflicts.append('source_changed_during_capture')
            if name == 'dashboard':
                families['yaml_sources'] = _unknown('yaml_sources', 'source_changed_during_capture')
    # A member added during any await invalidates every native family, even
    # when it was not a changed target. Never learn a replacement snapshot.
    if native is not None:
        try:
            final = await async_observe_discovery_inputs(hass, guard=guard)
            guard()
            if final != native:
                raise ValueError('changed')
        except (ValueError, OSError) as error:
            from .native_discovery_inputs import DiscoveryNativeWritePending
            if _settle_native and isinstance(error, DiscoveryNativeWritePending):
                raise
            for name in ('entity_registry', 'device_registry', 'config_entries', 'template', 'powercalc'):
                families[name] = _unknown(name, 'source_changed_during_capture')
            bound = None
            conflicts.append('source_changed_during_capture')
    # Every family await, including the final native readback, precedes this
    # last graph comparison. Keep the first graph; never adopt the later one.
    if families['yaml_sources'].status == 'COMPLETE':
        try:
            from .yaml_plan import verify_plan_sources
            yaml_unchanged = await _drained(hass.async_add_executor_job,
                lambda: verify_plan_sources(hass.config.config_dir, yaml))
            guard()
            if not yaml_unchanged:
                families['yaml_sources'] = _unknown('yaml_sources', 'source_changed_during_capture')
                conflicts.append('source_changed_during_capture')
        except PermissionError:
            families['yaml_sources'] = _unknown('yaml_sources', 'read_access_denied', denied=True)
        except (ValueError, OSError):
            families['yaml_sources'] = _unknown('yaml_sources', 'yaml_graph_unavailable')
    if native is not None:
        from .native_discovery_inputs import assert_discovery_managers_current
        try:
            assert_discovery_managers_current(hass, native, guard=guard)
        except (ValueError, OSError):
            for name in ('entity_registry', 'device_registry', 'config_entries', 'template', 'powercalc'):
                families[name] = _unknown(name, 'source_changed_during_capture')
            bound = None
            conflicts.append('source_changed_during_capture')
    guard()
    for domain, token in runtime_tokens.items():
        if token is not None:
            final_family, final_token = _runtime_family(hass, domain)
            if token != final_token or final_family != families[domain]:
                families[domain] = _unknown(domain, 'source_changed_during_capture')
                conflicts.append('source_changed_during_capture')
    if powercalc is not None:
        try:
            assert_powercalc_runtime_current(hass, powercalc, guard=guard)
            current = families['powercalc']
            # The collector adds private runtime inventory, not readiness. A failed
            # full-three read/fence must never be overwritten by partial evidence.
            if (native is not None and current.payload_json is not None
                    and families['config_entries'].status == 'COMPLETE'):
                payload = {'native_entries': json.loads(current.payload_json),
                           'runtime': json.loads(powercalc.payload_json)}
                families['powercalc'] = Family('powercalc', 'UNKNOWN', powercalc.reason,
                    _json(payload), powercalc.rows, powercalc.blockers)
        except PermissionError:
            families['powercalc'] = _unknown('powercalc', 'read_access_denied', denied=True)
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
            if families['powercalc'].status != 'DENIED':
                families['powercalc'] = _unknown('powercalc', 'powercalc_runtime_changed_during_capture')
            conflicts.append('source_changed_during_capture')
    elif powercalc_failure is not None and families['powercalc'].status != 'DENIED':
        families['powercalc'] = powercalc_failure
    from .discovery_final_fence import _ConsumerFence, _FinalFence, _attach, async_finalize_discovery
    consumer_fences = {}
    # Keep each still-COMPLETE consumer's ORIGINAL evidence independently.
    # A dashboard already refused above cannot erase unchanged Energy evidence.
    for name in ('dashboard','energy'):
        if families[name].status != 'COMPLETE':
            continue
        try:
            consumer_fences[name] = _ConsumerFence(hass,consumers,_plain,names=(name,))
        except Exception:
            families[name] = _unknown(name,'source_changed_during_capture')
            if name == 'dashboard':
                families['yaml_sources'] = _unknown('yaml_sources','source_changed_during_capture')
            conflicts.append('source_changed_during_capture')
    capture_id = uuid.uuid4().hex
    nonlocal_bound = [bound]
    from .persistence import PersistenceError
    physical_errors = set()
    consumer_errors = set()
    def physical_sources():
        # Reuse strict full-three physical reader with ORIGINAL manager bytes.
        # This worker never touches a native cache, manager or Recorder queue.
        if native is not None:
            from .native_discovery_inputs import _DiscoveryPinned, _SourceLocation
            pinned = _DiscoveryPinned(_SourceLocation(native.version,native.config_root),
                                      tuple(row.manager_json for row in native.files))
            try:
                if pinned.capture() != native:
                    raise ValueError('discovery_native_source_changed')
            finally:
                pinned.close()
        if yaml is not None:
            from .yaml_plan import verify_plan_sources
            if not verify_plan_sources(hass.config.config_dir, yaml):
                raise ValueError('discovery_yaml_source_changed')

    def physical():
        try:
            physical_sources()
        except (ValueError,OSError,KeyError,TypeError,RuntimeError,PersistenceError):
            physical_errors.add('source_changed_during_capture')
        for name,consumer_fence in consumer_fences.items():
            try:
                consumer_fence.physical()
            except (ValueError,OSError,KeyError,TypeError,RuntimeError,PersistenceError):
                consumer_errors.add(name)

    async def finish(output_guard):
        def current():
            guard()
            if output_guard is not guard:
                output_guard()
        current()
        if (recorder is not None and metadata is not None and historical is not None
                and any(families[k].status == 'COMPLETE' for k in ('history','statistics'))):
            from .recorder_guard import async_final_comparison
            if await async_final_comparison(recorder,mapping,metadata,historical,physical) is not True:
                for name in ('history','statistics'):
                    families[name] = _unknown(name,'recorder_changed_during_capture')
                conflicts.append('source_changed_during_capture')
        else:
            from .discovery_final_fence import _settled_physical
            await _settled_physical(hass,physical)
        # No awaits after this point: preserve live authorization, manager,
        # runtime and Powercalc guards at the same output continuation.
        current()
        for name,consumer_fence in consumer_fences.items():
            try:
                consumer_fence.check()
            except (ValueError,OSError,KeyError,TypeError,RuntimeError,PersistenceError):
                consumer_errors.add(name)
        if native is not None:
            from .native_discovery_inputs import assert_discovery_managers_current
            try:
                assert_discovery_managers_current(hass,native,guard=current)
            except (ValueError,OSError):
                physical_errors.add('source_changed_during_capture')
        if physical_errors:
            for name in ('entity_registry','device_registry','config_entries','template','powercalc',
                         'yaml_sources','history','statistics','dashboard','energy'):
                if families[name].status != 'DENIED':
                    families[name] = _unknown(name,'source_changed_during_capture')
            conflicts.append('source_changed_during_capture')
            nonlocal_bound[0] = None
        for name in consumer_errors:
            if families[name].status != 'DENIED':
                families[name] = _unknown(name,'source_changed_during_capture')
            if name == 'dashboard' and families['yaml_sources'].status != 'DENIED':
                families['yaml_sources'] = _unknown('yaml_sources','source_changed_during_capture')
            conflicts.append('source_changed_during_capture')
        for domain,token in runtime_tokens.items():
            if token is not None:
                actual,actual_token = _runtime_family(hass,domain)
                if token != actual_token or actual != families[domain]:
                    families[domain] = _unknown(domain,'source_changed_during_capture')
                    conflicts.append('source_changed_during_capture')
        if powercalc is not None:
            try:
                assert_powercalc_runtime_current(hass,powercalc,guard=current)
            except PermissionError:
                families['powercalc'] = _unknown('powercalc','read_access_denied',denied=True)
            except (ValueError,KeyError,TypeError,AttributeError,RecursionError):
                if families['powercalc'].status != 'DENIED':
                    families['powercalc'] = _unknown('powercalc','powercalc_runtime_changed_during_capture')
                conflicts.append('source_changed_during_capture')
        current()
        return _attach(DiscoveryCapture(capture_id,__version__,proposal_json,nonlocal_bound[0],
            tuple(families[name] for name in FAMILIES),tuple(sorted(set(conflicts)))),fence)
    fence = _FinalFence(hass,finish)
    initial = _attach(DiscoveryCapture(capture_id,__version__,proposal_json,bound,
        tuple(families[name] for name in FAMILIES),tuple(sorted(set(conflicts)))),fence)
    return await async_finalize_discovery(hass,initial,guard)
