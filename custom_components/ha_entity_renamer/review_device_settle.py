"""Qualify a bounded, read-only replan after a native DeviceRegistry save."""
from dataclasses import asdict
from hashlib import sha256
import logging

from .native_input_baseline import _KEYS, _json, _loads
from .transaction import Refused


_DEVICE_PATH = '.storage/' + _KEYS[1]
_DEVICE_FIELDS = frozenset('''area_id config_entry_id config_subentry_id configuration_url
    connections created_at disabled_by entry_type hw_version id identifiers labels
    composite_device_id composite_primary_config_entry split_at manufacturer model model_id
    modified_at name_by_user name has_composite_identifiers primary_config_entry serial_number
    sw_version via_device_id disabled_by_undefined
    orphaned_timestamp domain'''.split())
_DEVICE_LINKS = ('via_device_id', 'parent_device_id', 'composite_device_id')
_LOGGER = logging.getLogger(__name__)


class ReplanReviewDeviceSettle(Exception):
    """The old preparation must be discarded and built from fresh sources."""


def _device_rows(document):
    rows = {}
    for collection, entries in document.items():
        for row in entries:
            identity = row.get('id')
            if type(identity) is not str or not identity or identity in rows:
                raise Refused('review_native_settle_changed')
            rows[identity] = (collection, row)
    return rows


def _unrelated_device_change(original, current, entity_ids, device_ids):
    if original.version != current.version or original.config_root != current.config_root:
        return False
    old_entity, old_device, old_config = original.files
    entity, device, config = current.files
    if (entity != old_entity or config != old_config or device == old_device
            or device.key != old_device.key
            or (device.identity[0], device.identity[2], device.uid, device.gid)
            != (old_device.identity[0], old_device.identity[2], old_device.uid, old_device.gid)):
        return False
    before = _device_rows(_loads(old_device.manager_json))
    after = _device_rows(_loads(device.manager_json))
    changed = {identity for identity in before.keys() | after.keys()
               if _json(before.get(identity)) != _json(after.get(identity))}
    if not changed:
        return False
    selected = set(device_ids)
    for row in _loads(entity.manager_json)['entities']:
        if row.get('entity_id') in entity_ids and row.get('device_id') is not None:
            selected.add(row['device_id'])

    # Inspect both images so attaching to, detaching from or taking the native
    # identity of a protected device is treated as a relevant change.
    protected_tokens = set()
    edges = {}
    for rows in (before, after):
        for identity, (_, row) in rows.items():
            for key in _DEVICE_LINKS:
                peer = row.get(key)
                if peer is not None:
                    if type(peer) is not str or not peer:
                        return False
                    edges.setdefault(identity, set()).add(peer)
                    edges.setdefault(peer, set()).add(identity)
    pending = list(selected)
    while pending:
        neighbors = edges.get(pending.pop(), set()) - selected
        selected.update(neighbors)
        pending.extend(neighbors)
    if changed & selected:
        raise Refused('review_selected_source_changed')

    for rows in (before, after):
        for identity in selected & rows.keys():
            protected_tokens.update(_tokens(rows[identity][1]))
    for rows in (before, after):
        for identity in changed & rows.keys():
            collection, row = rows[identity]
            if protected_tokens.intersection(_tokens(row)):
                raise Refused('review_selected_source_changed')
            if collection == 'child_devices' or row.keys() - _DEVICE_FIELDS:
                return False
    return True


def _tokens(row):
    for key in ('connections', 'identifiers'):
        values = row.get(key, [])
        if type(values) is not list:
            raise Refused('review_native_settle_changed')
        for value in values:
            if (type(value) is not list or len(value) != 2
                    or any(type(piece) is not str for piece in value)):
                raise Refused('review_native_settle_changed')
            yield (key, *value)


def _preparation_image(session, native):
    """Compare two genuine preparations, excluding the qualified source slot."""
    from .native_template_state_composition import TemplateStateComposition
    composition = getattr(session, 'composition', None)
    baseline = getattr(session, '_review_baseline', None)
    if (type(composition) is not TemplateStateComposition or baseline is None
            or set(session.plan.required_scopes) - {'registry', 'yaml'}
            or getattr(session, 'foreign', None) is not None):
        return None
    receipt = session.receipt
    if (receipt.version != native.version or receipt.config_root != native.config_root
            or baseline.receipt != receipt):
        raise Refused('review_native_settle_changed')
    sources = {path: (digest, dev, ino) for path, digest, dev, ino in receipt.source_files}
    for file, observed in zip(baseline.files, native.files, strict=True):
        if (file.key != observed.key or file.raw != observed.raw
                or file.identity != observed.identity or file.manager_json != observed.manager_json
                or sources.get('.storage/' + file.key)
                != (sha256(observed.raw).hexdigest(), *observed.identity[:2])):
            raise Refused('review_native_settle_changed')

    # This projection is comparison data only. It never becomes a validation
    # receipt, accepted input state, plan, or source for a mutation.
    validation = asdict(receipt)
    validation['source_files'] = tuple(row for row in receipt.source_files if row[0] != _DEVICE_PATH)
    validation['source_directories'] = tuple((path, tuple(row for row in entries
        if path != '.storage' or row[0] != _KEYS[1]), names)
        for path, entries, names in receipt.source_directories)
    selected = tuple(asdict(change) for change in session.registry_changes)
    # YAML step identity and the candidate program seal include the full
    # receipt. Compare the checked YAML bytes and semantics from both plans.
    steps = tuple((step.adapter, None if step.adapter == 'yaml' else step.identity,
                   step.before_revision, step.after_revision)
                  for step in session.plan.steps)
    program = composition.state_config_program
    return {
        'validation': _json(validation),
        'registry_changes': _json(selected),
        'steps': steps,
        'yaml_plan': composition.yaml_plan,
        'yaml_sources': (composition.original_sources, composition.candidate_sources.sources),
        'yaml_program': (program.original_json, program.candidate_json, program.mapping,
                         program.physical_keys, program.source_locations, program.variable_locators_json),
        'source_history': _json(composition.source_history),
        'consumer_history': _json(composition.consumer_history),
        'native_consumers': session.consumers.native.observed,
        'runtime_consumers': session.consumers.runtime_sample,
    }


class ReviewDeviceSettle:
    def __init__(self):
        self.native = None
        self.expected = None
        self.preparation = None
        self.replans = 0

    def begin(self, observed):
        if self.expected is not None and observed != self.expected:
            raise Refused('review_native_settle_changed')
        self.native = observed

    def check(self, session):
        if self.expected is None:
            return
        current = _preparation_image(session, self.native)
        if current == self.preparation:
            return
        changed = tuple(key for key, value in self.preparation.items()
                        if current is None or value != current[key])
        _LOGGER.warning('Scoped Review preparation changed: %s', ','.join(changed))
        raise Refused('review_native_settle_changed')

    def replan(self, session, observed):
        self.check(session)
        if self.native.version in ('2026.11.1', '2026.12.0b3', '2026.12.3'):
            image = _preparation_image(session, self.native)
            if image is not None:
                entities = set(session.mapping) | set(session.entity_names)
                entities.update(row[2] for row in session.composition.physical_consumers)
                if _unrelated_device_change(self.native, observed, entities, session.device_names):
                    if self.replans >= 2:
                        raise Refused('review_native_settle_repeated')
                    self.expected, self.preparation = observed, image
                    self.replans += 1
                    raise ReplanReviewDeviceSettle()
        if self.expected is not None:
            raise Refused('review_native_settle_changed')
