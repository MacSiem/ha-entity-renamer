"""Durable state for an unqualified registry operation; no registry writer.

This component records an immutable, authenticated intent and observations. It
is not an apply endpoint and never calls a Home Assistant registry API. A future
caller must enforce authorization, locking and source revalidation itself.
"""
from __future__ import annotations

import asyncio
from copy import deepcopy
import hashlib
import json
import re

_ID = re.compile(r'[A-Za-z0-9_-]{1,80}\Z')
_TERMINAL = frozenset(('applied',))
_STATES = frozenset(('intent', 'awaiting_restart_verification', 'applied', 'unknown'))


def _encoded(value):
    raw = json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
    if len(raw) > 1024 * 1024:
        raise ValueError('unqualified_journal_limit')
    return raw


def _validate_plan(plan):
    if type(plan) is not list or not 1 <= len(plan) <= 1000:
        raise ValueError('unqualified_plan_invalid')
    identities = set()
    for row in plan:
        if type(row) is not dict or set(row) != {'kind', 'identity', 'before', 'after'}:
            raise ValueError('unqualified_plan_invalid')
        kind, identity = row['kind'], row['identity']
        if kind not in ('entity', 'device') or type(identity) is not str or not identity or len(identity) > 255:
            raise ValueError('unqualified_plan_invalid')
        if (kind, identity) in identities:
            raise ValueError('unqualified_plan_invalid')
        identities.add((kind, identity))
        keys = {'entity_id', 'name'} if kind == 'entity' else {'name_by_user'}
        for value in (row['before'], row['after']):
            if (type(value) is not dict or set(value) != keys or any(
                    item is not None and (type(item) is not str or len(item) > 255)
                    for item in value.values())):
                raise ValueError('unqualified_plan_invalid')
            if kind == 'entity' and (type(value['entity_id']) is not str or not value['entity_id']):
                raise ValueError('unqualified_plan_invalid')
        if row['before'] == row['after']:
            raise ValueError('unqualified_plan_invalid')
    _encoded(plan)


def fingerprint(actor, version, plan, reverse_of=None):
    if (type(actor) is not str or not actor or len(actor) > 255 or type(version) is not str
            or not version or len(version) > 80):
        raise ValueError('unqualified_scope_invalid')
    _validate_plan(plan)
    scope = {'actor': actor, 'version': version, 'plan': plan}
    if reverse_of is not None:
        if type(reverse_of) is not str or not _ID.fullmatch(reverse_of):
            raise ValueError('unqualified_reverse_invalid')
        scope['reverse_of'] = reverse_of
    return hashlib.sha256(_encoded(scope)).hexdigest()


def _decode(payload):
    if (type(payload) is not dict or set(payload) != {'schema', 'operations'}
            or type(payload['schema']) is not int or payload['schema'] != 1
            or type(payload['operations']) is not dict or len(payload['operations']) > 10000):
        raise ValueError('unqualified_journal_invalid')
    result = deepcopy(payload['operations'])
    for operation, row in result.items():
        if (type(operation) is not str or not _ID.fullmatch(operation) or type(row) is not dict
                or set(row) not in ({'actor', 'version', 'plan', 'fingerprint', 'state', 'boot_id'},
                                    {'actor', 'version', 'plan', 'fingerprint', 'state', 'boot_id', 'reverse_of'})
                or type(row['boot_id']) is not str or not _ID.fullmatch(row['boot_id'])
                or row['state'] not in _STATES
                or fingerprint(row['actor'], row['version'], row['plan'], row.get('reverse_of')) != row['fingerprint']):
            raise ValueError('unqualified_journal_invalid')
    reversed_operations = set()
    for row in result.values():
        if 'reverse_of' not in row:
            continue
        original_id = row['reverse_of']
        original = result.get(original_id)
        if (original is None or original['state'] != 'applied' or 'reverse_of' in original
                or original_id in reversed_operations or row['plan'] != reverse_plan(original['plan'])):
            raise ValueError('unqualified_reverse_invalid')
        reversed_operations.add(original_id)
    _encoded(payload)
    return result


def reverse_plan(plan):
    _validate_plan(plan)
    return [{'kind': row['kind'], 'identity': row['identity'],
             'before': deepcopy(row['after']), 'after': deepcopy(row['before'])} for row in plan]


def _matches(plan, observed):
    expected = [{'kind': row['kind'], 'identity': row['identity'], 'value': row['after']} for row in plan]
    try:
        return _encoded(observed) == _encoded(expected)
    except (TypeError, ValueError, OverflowError):
        return False


class UnqualifiedRegistryJournal:
    """An intent never grants a write; an ambiguous state is never replayed."""

    def __init__(self, store, boot_id):
        if type(boot_id) is not str or not _ID.fullmatch(boot_id):
            raise ValueError('unqualified_boot_id_invalid')
        self.store, self.boot_id = store, boot_id
        self.records = None
        self.restart_candidates = set()
        self.lock = asyncio.Lock()

    async def initialize(self):
        async with self.lock:
            if self.records is not None:
                raise ValueError('unqualified_journal_already_initialized')
            payload, exists = await self.store.load()
            rows = _decode(payload) if exists else {}
            self.restart_candidates = {key for key, row in rows.items()
                                       if row['state'] == 'awaiting_restart_verification'
                                       and row['boot_id'] != self.boot_id}
            changed = False
            for row in rows.values():
                if row['state'] == 'intent':
                    row['state'] = 'unknown'
                    changed = True
            if changed:
                try:
                    await self.store.save({'schema': 1, 'operations': rows})
                except BaseException:
                    self.restart_candidates.clear()
                    raise
            self.records = rows

    def _ready(self):
        if self.records is None:
            raise ValueError('unqualified_journal_unavailable')

    async def _save(self, rows):
        payload = {'schema': 1, 'operations': rows}
        checked = _decode(payload)
        try:
            await self.store.save(payload)
        except BaseException:
            self.records = None
            self.restart_candidates.clear()
            raise
        self.records = checked

    async def all(self):
        async with self.lock:
            self._ready()
            return deepcopy(self.records)

    async def status(self, operation):
        async with self.lock:
            self._ready()
            return deepcopy(self.records.get(operation))

    async def create_intent(self, operation, actor, version, plan, expected_fingerprint, *, reverse_of=None):
        async with self.lock:
            self._ready()
            if (type(operation) is not str or not _ID.fullmatch(operation)
                    or operation in self.records
                    or any(row['state'] not in _TERMINAL for row in self.records.values())):
                raise ValueError('unqualified_operation_blocked')
            if reverse_of is not None:
                original = self.records.get(reverse_of)
                if (original is None or original['state'] != 'applied' or 'reverse_of' in original
                        or any(row.get('reverse_of') == reverse_of for row in self.records.values())
                        or plan != reverse_plan(original['plan'])):
                    raise ValueError('unqualified_reverse_unavailable')
            digest = fingerprint(actor, version, plan, reverse_of)
            if digest != expected_fingerprint:
                raise ValueError('unqualified_fingerprint_mismatch')
            row = {'actor': actor, 'version': version, 'plan': deepcopy(plan),
                   'fingerprint': digest, 'state': 'intent', 'boot_id': self.boot_id}
            if reverse_of is not None:
                row['reverse_of'] = reverse_of
            await self._save({**self.records, operation: row})

    async def record_live_observation(self, operation, observed):
        async with self.lock:
            self._ready()
            row = self.records.get(operation)
            if row is None or row['state'] != 'intent':
                raise ValueError('unqualified_operation_not_intent')
            state = 'awaiting_restart_verification' if _matches(row['plan'], observed) else 'unknown'
            await self._save({**self.records, operation: {**row, 'state': state}})
            return state

    async def verify_after_restart(self, operation, observed):
        async with self.lock:
            self._ready()
            row = self.records.get(operation)
            if (row is None or row['state'] != 'awaiting_restart_verification'
                    or operation not in self.restart_candidates):
                raise ValueError('unqualified_restart_verification_unavailable')
            state = 'applied' if _matches(row['plan'], observed) else 'unknown'
            await self._save({**self.records, operation: {**row, 'state': state}})
            self.restart_candidates.discard(operation)
            return state


def native_unqualified_journal(hass):
    from homeassistant.helpers.storage import Store
    from .persistence import VerifiedStore
    import uuid
    from .const import DOMAIN
    # Integration reloads retain hass.data; only a new HA instance gets a new ID.
    boot_id = hass.data.setdefault(DOMAIN + '.unqualified_boot_id', uuid.uuid4().hex)
    key = 'ha_entity_renamer.unqualified_registry_journal'
    writer = Store(hass, 1, key, private=True, minor_version=1, atomic_writes=True)
    return UnqualifiedRegistryJournal(VerifiedStore(hass.config.path('.storage', key), key,
        writer.async_save, hass.async_add_executor_job), boot_id)
