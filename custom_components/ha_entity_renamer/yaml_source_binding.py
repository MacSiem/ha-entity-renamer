"""Server-owned ORIGINAL source/native evidence; never mutation authority.

Only hashes/keys leave the same isolated original checker. No replacement
receipt, changed projection semantics, native load or configuration execution.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import logging
import re
from typing import TYPE_CHECKING

from .native_input_baseline import _receipt_bytes
from .yaml_source_ledger import SourceLedger, source_graph_digest
from .template_source_evidence import OriginalTemplateSources, CandidateTemplateSources
from .yaml_validation import assert_proposal_matches

if TYPE_CHECKING:
    from .native_discovery_inputs import DiscoveryNativeFile, DiscoveryNativeInputs
    from .powercalc_source_binding import OriginalPowercalcSources
    from .powercalc_candidate_sources import CandidatePowercalcSources

_DOMAINS = ('automation', 'script')
_SHA = re.compile(r'[0-9a-f]{64}\Z')


class SourceBindingError(ValueError):
    """Sanitized source/evidence rejection without config contents."""


def _need(value):
    if not value:
        raise SourceBindingError('original_source_evidence_rejected') from None


@dataclass(frozen=True)
class NativeSourceDomain:
    domain: str
    projection: str | None
    rows: tuple[tuple[str, str, str], ...] | None


@dataclass(frozen=True)
class OriginalSourceEvidence:
    ledger: SourceLedger
    receipt_json: bytes
    domains: tuple[NativeSourceDomain, ...]
    template_sources: OriginalTemplateSources | None = None
    template_candidate_sources: CandidateTemplateSources | None = None
    powercalc_sources: OriginalPowercalcSources | None = None
    powercalc_candidate_sources: CandidatePowercalcSources | None = None

    @property
    def migration_ready(self):
        return False

    @property
    def sha256(self):
        import hashlib
        import json
        payload = {'receipt': self.receipt_json.decode('utf-8'),
                   'ledger': self.ledger.sha256,
                   'domains': [asdict(row) for row in self.domains]}
        if self.template_sources is not None:
            payload['template_sources'] = self.template_sources.sha256
        if self.template_candidate_sources is not None:
            payload['template_candidate_sources'] = self.template_candidate_sources.sha256
        if self.powercalc_sources is not None:
            payload['powercalc_sources'] = self.powercalc_sources.sha256
        if self.powercalc_candidate_sources is not None:
            payload['powercalc_candidate_sources'] = self.powercalc_candidate_sources.sha256
        return hashlib.sha256(json.dumps(payload, sort_keys=True,
            separators=(',', ':'), allow_nan=False).encode()).hexdigest()

    def domain_projection(self, domain):
        _need(domain in _DOMAINS)
        return next(row.projection for row in self.domains if row.domain == domain)

    def assert_receipt(self, receipt):
        try:
            _need(_receipt_bytes(receipt) == self.receipt_json)
        except (ValueError, TypeError):
            raise SourceBindingError('original_source_receipt_mismatch') from None


def seal_original_sources(receipt, plan, ledger, native, *,
                          template_ledger=None, template_native=None,
                          template_candidate_native=None):
    """Consume private output from the SAME original staging/check operation.

    This function validates binding/layout; it cannot turn client-provided
    hashes into proof. Installed composition owns the Plan, byte bundle,
    subprocess and this detached object. No public decoder or authority token.
    """
    try:
        receipt_json = _receipt_bytes(receipt)
        assert_proposal_matches(receipt, plan)
        _need(type(ledger) is SourceLedger
              and ledger.original_graph_sha256 == source_graph_digest(plan))
        sources = {row[0]: row[1:] for row in receipt.source_files}
        _need(all(sources.get(row.path) == (row.sha256, row.device, row.inode)
                  for row in plan.files))
        _need(type(native) is dict and set(native) in ({'version', 'domains'}, {'version', 'domains', 'idless_sources'})
              and native['version'] == receipt.version
              and type(native['domains']) is list and len(native['domains']) == 2)
        if 'idless_sources' in native:
            from .yaml_source_ledger import bind_idless_sources
            ledger = bind_idless_sources(ledger, native['idless_sources'])
        domains = []
        for item in native['domains']:
            _need(type(item) is list and len(item) == 3)
            domain, projection, rows = item
            _need(domain in _DOMAINS)
            if projection is None:
                _need(rows is None)
            else:
                _need(type(projection) is str and _SHA.fullmatch(projection)
                      and type(rows) is list and len(rows) <= 100_000)
                for row in rows:
                    _need(type(row) is list and len(row) == 3
                          and type(row[0]) is str and 0 < len(row[0]) <= 255
                          and all(type(value) is str and _SHA.fullmatch(value)
                                  for value in row[1:]))
                    if domain == 'automation' and row[0].startswith('\0automation:'):
                        _need(row[0] == '\0automation:' + row[1])
                keys = [row[0] for row in rows]
                _need(keys == sorted(set(keys)))
                if not ledger.findings:
                    ledger.match_native_keys(domain, tuple(keys))
            domains.append(NativeSourceDomain(domain, projection,
                tuple(tuple(row) for row in rows) if rows is not None else None))
        _need(tuple(row.domain for row in domains) == _DOMAINS)
        old = {domain: before for domain, before, _ in receipt.runtime_expected}
        _need(all(row.domain not in old or row.projection == old[row.domain]
                  for row in domains))
        template_sources = None
        if template_ledger is not None or template_native is not None:
            from .template_source_evidence import seal_template_sources
            _need(type(template_ledger) is SourceLedger
                  and template_ledger.original_graph_sha256 == source_graph_digest(plan))
            template_sources = seal_template_sources(receipt, template_ledger, template_native)
        candidate = None
        if template_candidate_native is not None:
            from .template_source_evidence import seal_template_candidate
            _need(template_sources is not None)
            candidate = seal_template_candidate(receipt, template_sources,
                                                template_candidate_native)
        return OriginalSourceEvidence(ledger, receipt_json, tuple(domains), template_sources, candidate)
    except (ValueError, TypeError, KeyError, AttributeError):
        raise SourceBindingError('original_source_evidence_rejected') from None


@dataclass(frozen=True)
class BoundSourceRow:
    domain: str
    native_key: str
    entity_id: str
    registry_id: str
    registry_row_sha256: str
    disposition: str


@dataclass(frozen=True)
class BoundSourceRuntime:
    evidence_sha256: str
    rows: tuple[BoundSourceRow, ...]
    blockers: tuple[str, ...]
    tokens: tuple

    @property
    def verified(self):
        return not self.blockers

    @property
    def migration_ready(self):
        return False


@dataclass(frozen=True, slots=True, eq=False)
class _RuntimeSourceSampler:
    """Task-local immutable row corpus; never serialized or accepted authority.

    Strong references pin the exact frozen observation/evidence and bytes, so a
    repeated sample need not hash or parse the entire manager document again.
    Live managers/projections and full source fences remain the caller's work.
    """
    _evidence: OriginalSourceEvidence
    _observed: DiscoveryNativeInputs
    _files: tuple[DiscoveryNativeFile, ...]
    _native: DiscoveryNativeFile
    _manager_json: bytes
    _rows: tuple[bytes, ...]

    @classmethod
    def bind(cls, evidence, observed):
        import json
        from .native_discovery_inputs import DiscoveryNativeFile, DiscoveryNativeInputs
        _need(cls is _RuntimeSourceSampler and type(evidence) is OriginalSourceEvidence
              and type(observed) is DiscoveryNativeInputs and type(observed.files) is tuple
              and all(type(row) is DiscoveryNativeFile for row in observed.files)
              and tuple(row.domain for row in evidence.domains) == _DOMAINS)
        matches = tuple(row for row in observed.files if row.key == 'core.entity_registry')
        _need(len(matches) == 1 and type(matches[0].manager_json) is bytes)
        native = matches[0]
        rows = tuple(json.dumps(row, sort_keys=True, separators=(',', ':'),
            allow_nan=False).encode() for row in json.loads(native.manager_json)['entities']
            if row.get('platform') in _DOMAINS
            and row.get('entity_id', '').split('.', 1)[0] == row.get('platform'))
        return cls(evidence, observed, observed.files, native, native.manager_json, rows)

    def sample(self, hass, evidence, observed, *, owned_automation=None):
        import json
        # Identity checks also reject equivalent replacement snapshots. Frozen
        # fields/bytes and strong refs prevent mutation or object-id reuse; no
        # digest of the full manager image is needed on this synchronous path.
        _need(type(self) is _RuntimeSourceSampler and evidence is self._evidence
              and observed is self._observed and observed.files is self._files
              and self._native.manager_json is self._manager_json)
        # Decode only qualifying rows into fresh local dicts. No mutable expected
        # row/projection is shared with a caller or a later sample.
        return _runtime_rows_sample(hass, evidence,
                                    (json.loads(row) for row in self._rows), owned_automation=owned_automation)

    def sample_at_positions(self, hass, evidence, observed, receipt, positions, *, owned_automation=None,
                            own_fence=None):
        """Read dependent runtimes against ORIGINAL checker seals at each phase.

        This is a synchronous semantic/UUID sample, not an effect or source
        admission. The owning accepted-input observer must separately validate
        its chain, physical source image, authorization and reload context.
        In particular, a caller choosing AFTER cannot manufacture its digest
        from the live projection: it comes only from the same sealed receipt.
        The ordinary ORIGINAL sampler above keeps its exact existing behavior.
        """
        import json
        import re
        from .transaction import Position
        _need(type(self) is _RuntimeSourceSampler and evidence is self._evidence
              and observed is self._observed and observed.files is self._files
              and self._native.manager_json is self._manager_json
              and type(positions) is tuple and len(positions) == len(_DOMAINS)
              and all(type(row) is tuple and len(row) == 2 for row in positions)
              and tuple(row[0] for row in positions) == _DOMAINS
              and all(row[1] in (Position.BEFORE, Position.AFTER)
                      and type(row[1]) is Position for row in positions))
        evidence.assert_receipt(receipt)
        expected = {domain: (before, after)
                    for domain, before, after in receipt.runtime_expected}
        overrides = []
        for domain, position in positions:
            if domain not in receipt.changed_domains:
                _need(domain not in expected)
                continue
            _need(domain in expected)
            before, after = expected[domain]
            _need(all(type(value) is str and re.fullmatch(r'[0-9a-f]{64}', value)
                      for value in (before, after))
                  and before == evidence.domain_projection(domain))
            if position is Position.AFTER:
                overrides.append((domain, after))
        if own_fence is None:
            rows = (json.loads(row) for row in self._rows)
        else:
            from .native_own_dependent_fence import NativeOwnDependentFence
            _need(type(own_fence) is NativeOwnDependentFence and own_fence.root.hass is hass
                  and own_fence.domain == 'automation')
            rows = own_fence.rows()
        result = _runtime_rows_sample(hass, evidence, rows,
            expected_projections=tuple(overrides), owned_automation=owned_automation)
        return result if own_fence is None else own_fence.normalize(result)


def _runtime_sample(hass, evidence, observed, *, owned_automation=None):
    """Default full-document path, with the same live verifier as bound samples."""
    def rows():
        import json
        native = next(row for row in observed.files if row.key == 'core.entity_registry')
        yield from json.loads(native.manager_json)['entities']
    return _runtime_rows_sample(hass, evidence, rows(), owned_automation=owned_automation)


def _runtime_rows_sample(hass, evidence, registry_rows, *, expected_projections=(), owned_automation=None, source_key_moves=(), script_dispatch=None):
    """Same native projections, plus full ORIGINAL registry/object bijection."""
    import hashlib
    import json
    from homeassistant.helpers import entity_registry as er
    from homeassistant.helpers.entity_component import DATA_INSTANCES, EntityComponent
    from .yaml_runtime_observer import NativeYAMLRuntimeReadback, _pending_native_work
    from .yaml_validation_worker import _fingerprint
    if _pending_native_work(hass, _DOMAINS):
        raise SourceBindingError('runtime_source_runtime_unavailable')
    # Materialize after the pending-work check, preserving default ordering.
    registry_rows = tuple(registry_rows)
    registry = hass.data.get(er.DATA_REGISTRY)
    _need(type(registry) is er.EntityRegistry)
    observer = NativeYAMLRuntimeReadback(hass, owned_automation=owned_automation, script_dispatch=script_dispatch)
    rows, tokens, blockers = [], [], set()
    for expected in evidence.domains:
        domain = expected.domain
        source_keys = set(evidence.ledger.keys_for_native_projection(domain))
        if domain == 'automation' and expected.rows is not None:
            evidence.ledger.match_native_keys(domain, tuple(row[0] for row in expected.rows))
            source_keys = {row[0] for row in expected.rows}
        _need(type(source_key_moves) is tuple and all(type(edge) is tuple and len(edge) == 3
              and all(type(part) is str and part for part in edge) for edge in source_key_moves))
        selected = tuple((old, new) for edge_domain, old, new in source_key_moves if edge_domain == domain)
        _need(all(edge_domain == 'script' for edge_domain, _, _ in source_key_moves)
              and len({old for old, _ in selected}) == len(selected)
              and len({new for _, new in selected}) == len(selected)
              and all(old in source_keys and new not in source_keys and old != new for old, new in selected))
        source_keys.difference_update(old for old, _ in selected)
        source_keys.update(new for _, new in selected)
        component = hass.data.get(DATA_INSTANCES, {}).get(domain)
        entities = tuple(component.entities) if component is not None else ()
        if component is None:
            _need(not entities)
            projection, identity = [], ()
        else:
            _need(type(component) is EntityComponent and component.hass is hass)
            projection, identity = observer._projection(domain)
            for entity in entities:
                _need(entity.platform in component._platforms.values()
                      and entity.platform.entities.get(entity.entity_id) is entity
                      and registry.async_get(entity.entity_id) is entity.registry_entry)
        tokens.append((domain, id(component), identity))
        actual_rows = tuple((row[0], _fingerprint(row[1]), _fingerprint(row))
                            for row in projection)
        # AFTER projections are sealed by sample_at_positions using this SAME
        # ORIGINAL receipt. Their whole-projection hash covers every row/body;
        # the complete ledger/registry/live bijection below remains mandatory.
        override = dict(expected_projections).get(domain)
        if (expected.projection is None or expected.rows is None):
            blockers.add('runtime_source_native_projection_unavailable')
        elif (_fingerprint(projection) != (override or expected.projection)
              or override is None and actual_rows != expected.rows):
            blockers.add('runtime_source_projection_mismatch')
        from .yaml_validation_worker import _automation_key
        live = {(_automation_key(entity.unique_id, entity.raw_config) if domain == 'automation'
                 else entity.unique_id): entity for entity in entities}
        if len(live) != len(entities):
            raise SourceBindingError('runtime_source_runtime_unavailable')
        candidates = [row for row in registry_rows if row.get('platform') == domain
                      and row.get('entity_id', '').split('.', 1)[0] == domain]
        grouped = {}
        for row in candidates:
            key = row['unique_id']
            if (script_dispatch is not None and domain == 'script'
                    and row['id'] == script_dispatch.change.identity):
                handoff = script_dispatch.witness.source_handoff
                entity = handoff.script_dispatch_image(script_dispatch)
                key = entity.unique_id
            grouped.setdefault(key, []).append(row)
        for key in sorted(source_keys | set(grouped) | set(live)):
            if domain == 'automation' and key.startswith('\0automation:'):
                entity = live.get(key)
                if key not in source_keys or entity is None or entity.registry_entry is not None:
                    blockers.add('runtime_source_idless_identity_unverified')
                    continue
                # The observer's identity token pins this exact object, Script,
                # entity_id and full projection; there is no registry row.
                rows.append(BoundSourceRow(domain, key, entity.entity_id, '', '', 'loaded'))
                continue
            entries = grouped.get(key, ())
            if len(entries) != 1:
                blockers.add('runtime_source_registry_identity_unverified')
                continue
            row, entity = entries[0], live.get(key)
            current = registry.async_get(row['entity_id'])
            dispatch_row = (script_dispatch is not None and domain == 'script'
                            and row['id'] == script_dispatch.change.identity)
            _need(current is not None and current.id == row['id']
                  and (current.unique_id == key or dispatch_row
                       and current is script_dispatch.witness.source_handoff.new_row)
                  and current.platform == domain)
            if key not in source_keys:
                disposition = 'runtime_only' if entity is not None else 'registry_only'
                if entity is not None:
                    blockers.add('runtime_source_inventory_mismatch')
            elif row.get('disabled_by') is not None:
                disposition = 'registry_disabled'
                blockers.add('runtime_source_disabled_entry_unverified')
            elif entity is None:
                disposition = 'runtime_missing'
                blockers.add('runtime_source_registry_identity_unverified')
            else:
                disposition = 'loaded'
                _need(entity.entity_id == row['entity_id'] and entity.registry_entry is current)
            digest = hashlib.sha256(json.dumps(row, sort_keys=True,
                separators=(',', ':'), allow_nan=False).encode()).hexdigest()
            rows.append(BoundSourceRow(domain, key, row['entity_id'], row['id'], digest, disposition))
    return tuple(rows), tuple(sorted(blockers)), tuple(tokens)


async def async_bind_original_runtime(hass, receipt, evidence, *, guard, owned_automation=None,
                                      propagate_pending=False, input_state=None):
    """Detached source/runtime observation before preparation; never a write fence.

    The exact ORIGINAL receipt guards all staging/auxiliary inputs. Existing
    native full-three readers bind raw storage and manager identity. A final
    source read and synchronous manager/runtime sample close late-await drift;
    apply still needs its own original CAS, lease and accepted receipt chain.
    """
    import asyncio
    import hashlib
    from .native_discovery_inputs import (DiscoveryNativeInputsError, async_observe_discovery_inputs,
                                          assert_discovery_managers_current)
    from .native_input_baseline import _KEYS
    from .yaml_validation import _settled_executor, assert_validation_current
    def check():
        if guard() is False:
            raise PermissionError('runtime_source_permission_denied')
    check()
    _need(type(evidence) is OriginalSourceEvidence)
    evidence.assert_receipt(receipt)
    if input_state is not None:
        from .accepted_input_state import AcceptedInputState
        _need(type(input_state) is AcceptedInputState)
    def source_check():
        if input_state is None:
            assert_validation_current(receipt)
        else:
            input_state.assert_current(receipt)
    def result(rows=(), blockers=(), tokens=()):
        return BoundSourceRuntime(evidence.sha256, rows, blockers, tokens)
    if evidence.ledger.findings:
        return result(blockers=('runtime_source_inventory_unverified',))
    def assert_original_native(observed):
        # Compare the complete native set, not just whichever rows an observer
        # happened to return. This is still the exact ORIGINAL, never a new
        # receipt or authority to accept a changed registry.
        _need(observed.version == receipt.version and observed.config_root == receipt.config_root)
        _need(tuple(row.key for row in observed.files) == _KEYS)
        if input_state is None:
            files = {path: (digest, device, inode) for path, digest, device, inode in receipt.source_files}
            for row in observed.files:
                _need(files.get('.storage/' + row.key) == (
                    hashlib.sha256(row.raw).hexdigest(), *row.identity[:2]))
        else:
            _need(input_state.matches_observed(observed))
    try:
        observed = await async_observe_discovery_inputs(hass, guard=check)
        check()
        assert_original_native(observed)
        await _settled_executor(hass, source_check)
        check()
    except PermissionError:
        raise
    except ValueError as error:
        from .native_discovery_inputs import DiscoveryNativeWritePending
        if propagate_pending and isinstance(error, DiscoveryNativeWritePending):
            raise
        from .yaml_validation_worker import _checker_diagnostic
        logging.getLogger(__name__).warning('Native source inputs unavailable: %s',
                                           _checker_diagnostic(error))
        reason = ('native_input_limit' if isinstance(error, DiscoveryNativeInputsError)
                  and str(error) == 'native_input_limit' else 'runtime_source_inputs_changed')
        return result(blockers=(reason,))
    try:
        first = _runtime_sample(hass, evidence, observed, owned_automation=owned_automation)
        await asyncio.sleep(0)
        check()
        await _settled_executor(hass, source_check)
        check()
        assert_discovery_managers_current(hass, observed, guard=check)
        assert_original_native(observed)
        last = _runtime_sample(hass, evidence, observed, owned_automation=owned_automation)
        if first != last:
            return result(blockers=('runtime_source_observation_changed',))
        return result(*last)
    except PermissionError:
        raise
    except (ValueError, KeyError, AttributeError, TypeError) as error:
        from .native_input_baseline import NativeInputWritePending
        if propagate_pending and isinstance(error, NativeInputWritePending):
            raise
        from .yaml_validation_worker import _checker_diagnostic
        logging.getLogger(__name__).warning('Native source observation unavailable: %s',
                                           _checker_diagnostic(error))
        return result(blockers=('runtime_source_runtime_unavailable',))
