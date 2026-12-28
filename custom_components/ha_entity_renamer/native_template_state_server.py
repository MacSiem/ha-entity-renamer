"""Server-owned selective full-state Template migration, one ORIGINAL and Plan.

Private factory only. It extends the existing trusted lock/auth/store/history
lifecycle; exact source program selects the separate YAML/registry effect mode.
No profile, receipt, root, callback or preparation is supplied by a request.
"""
from __future__ import annotations
import asyncio
import json
import logging
from pathlib import Path
import uuid

from .transaction import Refused, Plan, Step, Position
from .native_template_yaml_server import NativeTemplateYAMLServer, _registry_history_mapping
from .native_template_forward import _UnchangedConsumers
from .native_input_baseline import _drained
from .native_template_state_composition import TemplateStateComposition, MixedTemplateStateComposition, ExternalStateComposition, ControlledReloadComposition, ControlledReloadEntryComposition
from .controlled_script_composition import ControlledScriptComposition, is_controlled_script
from .native_registry_receipts import RegistryReceiptChain, RegistryRawObservation, native_registry_receipt_store
from .prepared import encode_change, decode_change
from .native_script_program_composition import ScriptTemplateStateComposition
from .native_automation_program_composition import AutomationTemplateStateComposition
from .controlled_powercalc_composition import ControlledPowercalcComposition
from .native_utility_yaml_wiring import registry_adapter as _utility_registry_adapter


async def _cooperative_scope(scope):
    """Give native events a turn, then revalidate every existing witness."""
    await asyncio.sleep(0)
    scope()


def _dependent_automation_runtime_unavailable(receipt, controlled_reload):
    """A controlled reload without a native automation runtime seal is unsupported here.

    The validation worker records None when this Core is not qualified for the
    native automation projection. Refuse with the typed scope reason before the
    integrity check; equal seals remain an integrity error there.
    """
    return controlled_reload is True and any(
        type(row) is tuple and len(row) == 3 and row[0] == 'automation'
        and (row[1] is None or row[2] is None)
        for row in receipt.runtime_expected)


def _need(value, reason):
    if not value:
        raise Refused('template_state_server_' + reason)


def _log_registry_mismatch(actual, wanted):
    """Emit only fixed diagnostic codes and strictly typed evidence flags."""
    reasons = frozenset({'registry_identity_missing_or_ambiguous', 'registry_revision_conflict',
        'registry_destination_occupied', 'live_state_changed_during_readback',
        'native_persistence_pending', 'scoped_evidence_incomplete', 'native_readback_failed'})
    reason = getattr(actual, 'reason', None)
    position = getattr(actual, 'position', None)
    reason = reason if type(reason) is str and reason in reasons else 'other'
    position = position if type(position) is str and position in ('before', 'after', 'conflict', 'unknown') else 'other'
    expected = wanted.value if wanted is Position.BEFORE or wanted is Position.AFTER else 'other'
    flags = tuple(value if type(value) is bool else None for value in (
        getattr(actual, 'identity', None), getattr(actual, 'runtime', None),
        getattr(actual, 'durability', None), getattr(actual, 'recorder_metadata', None),
        getattr(actual, 'complete_history', None)))
    logging.getLogger(__name__).warning(
        'Registry evidence mismatch: reason=%s position=%s wanted=%s identity=%s runtime=%s durability=%s metadata=%s history=%s',
        reason, position, expected, *flags)


def _powercalc_group_helper_coverage(plans, rows, previous, mapping):
    """Qualify only the metadata of the proven group, never unknown helpers."""
    if previous is None:
        return False
    entries = {row['config_entry_id']: row['entity_id'] for row in rows
               if row.get('config_entry_id') is not None
               and (row.get('entity_id'), row.get('id')) in
                   {(group.entity_id, group.registry_id) for group in previous.groups}
               and row['entity_id'] in mapping and row.get('platform') == 'powercalc'}
    accepted = set()
    for plan in plans:
        if not plan.blocked and not plan.changes:
            continue
        before = plan.before
        entry_id = before.get('identity', {}).get('entry_id')
        group_id = entries.get(entry_id)
        if (group_id is None or entry_id in accepted or plan.changes
                or before.get('domain') != 'powercalc'
                or before.get('data', {}).get('_energy_entity') != group_id
                or before.get('data', {}).get('force_calculate_group_energy') is not False
                or len(plan.markers) != 2
                or {(marker.path, marker.code) for marker in plan.markers} != {
                    (('data', '_energy_entity'), 'unsupported_helper_reference'),
                    (('data', 'force_calculate_group_energy'), 'powercalc_group_membership_unverified')}):
            return False
        accepted.add(entry_id)
    return accepted == set(entries)


from .native_template_prefix_recovery import acknowledged_registry_prefix as _acknowledged_registry_prefix


class NativeTemplateStateServer(NativeTemplateYAMLServer):
    async def _controlled_periodic_call(self, action):
        if type(self.composition) is not ControlledPowercalcComposition:
            return await action()
        from .powercalc_periodic_lease import PowercalcPeriodicLease
        prepared = await PowercalcPeriodicLease.prepare_controlled(self, guard=self._scope)
        periodic = PowercalcPeriodicLease.acquire_controlled(self, prepared, guard=self._scope)
        self.controlled_periodic = periodic
        primary = None
        try:
            return await action()
        except BaseException as error:
            primary = error
            raise
        finally:
            try:
                periodic.release()
            except BaseException as error:
                if primary is None:
                    raise
                primary.add_note('periodic release failed: ' + str(error))
                for note in getattr(error, '__notes__', ()):
                    primary.add_note(note)
            finally:
                self.controlled_periodic = None

    async def apply(self):
        return await self._controlled_periodic_call(self._apply_with_lifecycle)

    async def _apply_with_lifecycle(self):
        if (type(self.composition) is ExternalStateComposition
                and not self.composition.controlled_reload
                and getattr(self, 'homekit_yaml_binding', None) is None):
            self._scope()
            _need(asyncio.current_task() is self.task and self.bound and not self.used
                  and set(self.receipt.changed_domains) == {'template', 'utility_meter'}
                  and getattr(self, 'utility_yaml_binding', None) is not None,
                  'utility_external_scope_unqualified')
            self.used = True
            await self.refresh()
            self._scope()
            await self._fresh_stores(None)
            await self._common(False, initial=True)
            coordinator = self._coordinator()
            result = await coordinator.apply(self.plan, self.plan.fingerprint, self.operation_id)
            self._scope()
            _need(result.status == 'applied', 'utility_apply_unresolved')
            await self._terminal(result, rollback=False)
            _need(await coordinator.adapters['registry'].verify(self.plan) is True,
                  'utility_terminal_readback_unconfirmed')
            self._scope()
            return result
        if getattr(self, 'homekit_yaml_binding', None) is None:
            return await super().apply()
        self._scope()
        _need(asyncio.current_task() is self.task and self.bound and not self.used,
              'no_replay')
        _need(set(self.receipt.changed_domains) <= {'automation', 'script', 'template', 'homekit', 'utility_meter', 'powercalc'}
              and 'homekit' in self.receipt.changed_domains,
              'homekit_mixed_lifecycle_unsupported')
        self.used = True
        await self.refresh()
        self._scope()
        await self._fresh_stores(None)
        await self._common(False, initial=True)
        from .native_template_yaml_server import _controlled_reload
        if _controlled_reload(self.composition) and 'automation' in self.receipt.changed_domains:
            from .native_automation_transition import NativeAutomationTransition
            transition = NativeAutomationTransition(self.hass, allow_running=True)
            await transition.prepare_preserving_enabled()
            self.controlled_automation = transition
            self.observer.controlled_automation = transition
            self._scope()
        from .native_homekit_lifecycle_driver import HomeKitLifecycleDriver
        return await HomeKitLifecycleDriver(self).apply()

    async def rollback(self):
        return await self._controlled_periodic_call(self._rollback_with_lifecycle)

    async def _rollback_with_lifecycle(self):
        self._scope()
        if 'homekit' in self.receipt.changed_domains:
            raise Refused('homekit_native_rollback_lifecycle_required')
        if 'utility_meter' in self.receipt.changed_domains:
            raise Refused('utility_yaml_rollback_lifecycle_required')
        return await super().rollback()

    async def _bind_external_consumers(self):
        """Reopen live consumers against the same immutable original plan."""
        _need(type(self.composition) in (ExternalStateComposition, ControlledPowercalcComposition)
              and bool(self.composition.external_source_proof), 'external_composition_required')
        from .helper_observers import RegistryMappingProof
        proofs = tuple(RegistryMappingProof(old, new, change.identity)
                       for change in self.registry_changes for old, new in change.mapping.items())
        _need({(proof.old, proof.new) for proof in proofs} == set(self.mapping.items()),
              'external_registry_proof_required')
        domains = set(self.receipt.changed_domains)
        if 'homekit' in domains:
            from .native_homekit_yaml_binding import HomeKitYAMLBinding
            from .native_homekit_helper_adapter import prepare_entries
            self.homekit_yaml_binding = await HomeKitYAMLBinding.capture(
                self.hass, self.mapping, self.receipt, proofs, guard=self._scope)
            expected = prepare_entries(self.homekit_yaml_binding)
            from .helper_transaction import PreparedHelper
            helpers = tuple(decode_change(self.preparations.resolve(step.prepared_ref,
                self.digests[step.prepared_ref])) for step in self.plan.steps if step.adapter == 'helpers')
            actual = tuple(change for change in helpers if type(change) is PreparedHelper
                           and change.before.get('domain') == 'homekit')
            _need(len(actual) == len(expected) and set(change.identity for change in actual)
                  == set(change.identity for change in expected)
                  and all(change in expected for change in actual), 'homekit_helper_preparation_changed')
            from .native_helper_lifecycle import native_helper_lifecycle_store
            self.homekit_lifecycle_store = native_helper_lifecycle_store(self.hass, self.preparations)
            await self.homekit_lifecycle_store.initialize()
            self._scope()
        if 'utility_meter' in domains:
            from .native_utility_yaml_binding import prepare_utility_binding
            self.utility_yaml_binding = await prepare_utility_binding(
                self.hass, self.mapping, self.receipt, guard=self._scope)

    async def _inspect_external_consumers(self):
        """Fresh, read-only terminal proof; it never grants an inverse writer."""
        from .helper_plan import snapshot_equal
        from .helper_observers import RegistryMappingProof
        from .native_template_state_composition import ExternalStateComposition
        _need(type(self.composition) in (ExternalStateComposition, ControlledPowercalcComposition)
              and bool(self.composition.external_source_proof) and self.record.status == 'applied' and self.record.direction == 'forward',
              'external_inspection_scope')
        reverse = {new: old for old, new in self.mapping.items()}
        seals = tuple((domain, after, before) for domain, before, after in self.receipt.runtime_expected)
        domains = set(self.receipt.changed_domains)
        if 'homekit' in domains:
            from .native_homekit_filter import HomeKitFilterPhase
            from .native_homekit_helper_observers import NativeHomeKitHelperObservers
            from .native_homekit_yaml_binding import HomeKitYAMLBinding
            from .native_homekit_recovery_status import classify
            from .native_helper_lifecycle import native_helper_lifecycle_store
            phase = HomeKitFilterPhase(self.hass, reverse, seals)
            _need(phase.position == 'before', 'homekit_inspection_position')
            changed = [(before, after) for before, after in zip(
                phase.capture.entries, phase.capture.expected, strict=True)
                if not snapshot_equal(before, after)]
            from .helper_transaction import PreparedHelper
            helpers = [decode_change(self.preparations.resolve(step.prepared_ref,
                self.digests[step.prepared_ref])) for step in self.plan.steps if step.adapter == 'helpers']
            prepared = [item for item in helpers if type(item) is PreparedHelper
                        and item.before.get('domain') == 'homekit']
            _need(len(changed) == len(prepared) and all(any(
                snapshot_equal(before, item.after) and snapshot_equal(after, item.before)
                for item in prepared) for before, after in changed), 'homekit_inspection_preparations')
            proofs = tuple(RegistryMappingProof(new, old, change.identity)
                           for change in self.registry_changes for old, new in change.mapping.items())
            await NativeHomeKitHelperObservers.capture(self.hass, [before for before, _ in changed], proofs)
            binding = object.__new__(HomeKitYAMLBinding)
            binding.hass, binding.mapping, binding.phase = self.hass, reverse, phase
            _need(binding.verify('before') is True, 'homekit_inspection_runtime')
            store = native_helper_lifecycle_store(self.hass, self.preparations)
            await store.initialize()
            self._scope()
            _need(classify(self.preparations, store, self.record) is True,
                  'homekit_inspection_lifecycle')
            phase.check()
        if 'utility_meter' in domains:
            from .native_utility_yaml_binding import UtilityYAMLBinding
            from .native_utility_yaml_receipt import inspect_accepted
            binding = UtilityYAMLBinding.capture(self.hass, reverse, seals)
            _need(binding.check_prefix(frozenset()) is True, 'utility_inspection_projection')
            inspect_accepted(binding.handoff, self.preparations, self.operation_id,
                             self.plan, self.registry_changes)
        self._scope()
        _need(await self.journal.load(self.operation_id) == self.record, 'external_inspection_phase_changed')
        self._scope()
        return True

    async def _prefix_current(self, record):
        """Read-only classification of the exact acknowledged physical prefix.

        The original YAML is still installed. Each registry UUID/metadata,
        accepted full-three input, live Template binding, source, consumer and
        finite-history fence is independently checked; no journal is advanced.
        """
        from .native_registry import NativeRegistryBridge, NativeRegistryIO
        from .native_template_state_binding import async_observe_accepted_state_bindings
        from .native_template_state_composition import TemplateStateComposition
        from .transaction import PhaseContext
        pc_prefix = getattr(self, 'powercalc_prefix_recovery', False)
        _need(type(self.composition) in (TemplateStateComposition, ScriptTemplateStateComposition,
                                         AutomationTemplateStateComposition, ControlledPowercalcComposition)
              and (_acknowledged_registry_prefix(record) or pc_prefix) and record.plan == self.plan
              and await self.journal.load(self.operation_id) == record,
              'acknowledged_prefix_required')
        self._scope()
        bridge = NativeRegistryBridge(NativeRegistryIO(self.hass), self.recorder,
                                       native_images=self.chain.accepted_documents)
        if pc_prefix:
            from .controlled_powercalc_prefix_readback import observe_inactive_prefix
            reader = self.chain
            if reader.writable:
                reader = RegistryReceiptChain.reopen(self.receipt_store, self.operation_id,
                    self.plan, self.receipt, self.digests)
            await observe_inactive_prefix(self.hass, reader, record, guard=self._scope)
        for index, change in enumerate(self.registry_changes):
            # Inactive Powercalc entities cannot supply ordinary live runtime
            # probes; the complete registry documents and handoff cover them.
            if pc_prefix and change.before.get('platform') == 'powercalc':
                continue
            actual = await bridge.inspect(change)
            self._scope()
            wanted = 'after' if record.phases[index] == 'verified' else 'before'
            _need(actual.position == wanted, 'prefix_source_identity_or_history_changed')
        state = self.chain.reconstruct_inputs()
        position = await self.observer.position_at_inputs(self.change, state)
        self._scope()
        if position is not Position.BEFORE:
            # Only a single acknowledged ordinary source prefix. Original YAML
            # can reconstruct its original Template bindings after process loss;
            # prove those live twice rather than trusting a historical receipt.
            change = self.registry_changes[0]
            _need(type(self.composition) is TemplateStateComposition
                  and len(self.registry_changes) == 1
                  and record.phases == ('verified', 'pending')
                  and change.before.get('platform') not in ('template', 'automation', 'script')
                  and len(change.mapping) == 1, 'cold_original_prefix_unsupported')
            self.observer.runtime_original = True
            position = await self.observer.position_at_inputs(self.change, state)
            self._scope()
            _need(position is Position.BEFORE, 'prefix_yaml_or_runtime_changed')
            self.cold_original_prefix = True
        witness = self.observer.runtime_check(Position.BEFORE)
        actual = await async_observe_accepted_state_bindings(self.hass, self.chain,
            self.program, guard=self._scope,
            runtime_original=getattr(self, 'cold_original_prefix', False))
        self._scope()
        active = frozenset(next(iter(change.mapping)) for index, change in enumerate(self.registry_changes)
                           if change.mapping and record.phases[index] == 'verified')
        identities = self.observer.identities_at(active)
        runtime_active = frozenset() if getattr(self, 'cold_original_prefix', False) else active
        _need(actual.prefix.active == runtime_active and actual.yaml_position == 'original'
              and len(actual.rows) == len(identities)
              and {(row.entity.entity_id, row.registry_id) for row in actual.rows} == identities,
              'prefix_consumer_identity_changed')
        observed = await self._observe()
        self.chain.expected(PhaseContext(record, len(record.plan.steps) - 1), tuple(
            RegistryRawObservation(row.key, row.raw, row.identity) for row in observed.files))
        _need(await self.journal.load(self.operation_id) == record, 'prefix_phase_changed')
        self._scope()
        # Last awaited physical worker includes the finite SQL content. Only
        # synchronous input/runtime/manager suffix checks follow it.
        await self._final_history(state, witness)
        return True

    async def _prepare(self):
        from .yaml_plan import plan_yaml
        from .yaml_validation import async_validate_proposed_with_template_state_sources
        from .native_template_state_yaml import capture_template_state_yaml
        from .native_registry import NativeRegistryBridge, NativeRegistryIO
        from .native_input_baseline import async_capture_native_input_baseline
        mixed_powercalc = getattr(self, 'mixed_powercalc', False)
        pc_candidate = pc_original = pc_sources = pc_energy = None
        root = Path(self.hass.config.config_dir).resolve()
        if mixed_powercalc:
            from .core_profile import __version__
            from homeassistant.components.energy.data import async_get_manager
            from .energy_native import NativeEnergy
            from .native_registry import NativeRegistryIO
            from .powercalc_runtime_observer import capture_powercalc_runtime
            from .powercalc_public_server import _read_original
            from .powercalc_public_candidate import build_candidate
            native_energy = NativeEnergy(self.hass, await async_get_manager(self.hass),
                                         allow_generated_costs=True)
            before_energy, proposed_energy = await native_energy.plan(self.mapping)
            self._scope()
            _need(proposed_energy is None or not proposed_energy.markers, 'powercalc_energy_coverage_unverified')
            if proposed_energy is not None and proposed_energy.changes:
                pc_energy = native_energy.prepare(before_energy, proposed_energy)
            self.powercalc_capture = capture_powercalc_runtime(self.hass, guard=self._scope)
            objects = json.loads(self.powercalc_capture.payload_json)['objects']
            rows = NativeRegistryIO(self.hass).document('entity')['entities']
            selected = {row['entity_id']: row for row in rows if row.get('entity_id') in self.mapping}
            sources = {source['entity_id'] for row in objects
                       if type(source := row.get('fields', {}).get('_source_entity')) is dict
                       and type(source.get('entity_id')) is str and source['entity_id'] in selected
                       and selected[source['entity_id']].get('platform') not in
                           ('powercalc', 'template', 'automation', 'script')}
            _need(bool(sources), 'powercalc_source_unqualified')
            pc_sources = tuple(sorted(sources))
            _need(len(pc_sources) == 1 or __version__ in ('2026.11.0', '2026.11.1', '2026.12.0b3', '2026.12.3'),
                  'powercalc_multi_source_version_unsupported')
            pc_original, energy_raw = await _drained(self.hass.async_add_executor_job,
                lambda: _read_original(root, pc_energy is not None))
            self._scope()
        self.consumers = await _UnchangedConsumers.capture(self.hass, self.mapping, guard=self._scope,
            _powercalc_energy=pc_energy, _dashboard_effects=True)
        self._scope()
        dashboard_observed = self.consumers.dashboard_observed
        dashboard_storage = dashboard_yaml = None
        dashboard_routes = ()
        if dashboard_observed.dashboard.status == 'COMPLETE':
            from .dashboard_storage_semantics import qualify_dashboard_storage, async_prepare_dashboard_storage
            dashboard_routes = tuple(row.filename for row in dashboard_observed.dashboard.value.yaml_sources)
            changes = qualify_dashboard_storage(dashboard_observed, self.mapping)
            if changes or dashboard_routes:
                dashboard_storage = await async_prepare_dashboard_storage(
                    self.hass, dashboard_observed, self.mapping, guard=self._scope)
        # Identify the native Script-key proposal BEFORE source planning. This
        # is only the source-checker opt-in; the later Root qualifier still
        # refuses this shape until registry/service/lifecycle are implemented.
        # Retain an actual caller/service census across every staging await.
        io = NativeRegistryIO(self.hass)
        source_rows = io.document('entity')['entities']
        owned_script = []
        for old, new in self.mapping.items():
            hits = [row for row in source_rows if row.get('entity_id') == old]
            if (len(hits) == 1 and hits[0].get('platform') == 'script'
                    and type(hits[0].get('unique_id')) is str
                    and old == 'script.' + hits[0]['unique_id']
                    and new != old):
                owned_script.append(old)
        _need(len(owned_script) <= 1, 'own_script_service_scope_unsupported')
        owned_script = tuple(owned_script)
        inventory = service_audit = service_recipients = None
        if owned_script:
            from .native_own_id_inventory import NativeOwnIDInventory
            from .native_own_script_service_audit import NativeOwnScriptServiceAudit
            from .native_own_script_service_recipients import NativeOwnScriptServiceRecipients
            old = owned_script[0]
            inventory = NativeOwnIDInventory.capture(self.hass, {old: self.mapping[old]}, allow_running=True)
            service_audit = await NativeOwnScriptServiceAudit.capture(
                self.hass, inventory, guard=self._scope)
            service_recipients = await NativeOwnScriptServiceRecipients.capture(
                self.hass, inventory, guard=self._scope, scene_fence=self.scene_fence)
        # Qualify one numeric ConfigEntry before the shared source checker.
        # Other entries or blocked helpers retain their existing refusal.
        from .helper_native import inventory as helper_inventory
        from .controlled_template_entry_preparation import prepare_controlled_template_entry
        plans = helper_inventory(self.hass, self.mapping)
        from .native_utility_yaml_guard import assert_utility_yaml_not_affected, UtilityYAMLActivationUnavailable
        utility_refusal = None
        try:
            assert_utility_yaml_not_affected(self.hass, self.mapping)
        except UtilityYAMLActivationUnavailable as error:
            utility_refusal = error
        template_plans = [item for item in plans if item.before.get('domain') == 'template']
        from .helper_native import UnsupportedEntryReferences, partition_entry_coverage
        homekit_plans = tuple(item for item in plans if item.before.get('domain') == 'homekit'
                              and item.changes and not item.blocked)
        homekit_refusal = UnsupportedEntryReferences(homekit_plans, self.mapping) if homekit_plans else None
        other_plans = tuple(item for item in plans if item not in template_plans and item not in homekit_plans
                            and not (mixed_powercalc and item.before.get('domain') == 'powercalc'))
        blocked, self.config_entry_limitations = partition_entry_coverage(other_plans, self.mapping)
        if blocked:
            refusal = UnsupportedEntryReferences(other_plans, self.mapping)
            refusal.sources = blocked
            raise refusal
        entry_change = None
        from .helper_native import template_entries_require_lifecycle
        if template_entries_require_lifecycle(template_plans):
            _need(len(template_plans) == 1, 'template_entry_scope_unsupported')
            matched = []
            for source_id in self.mapping:
                try:
                    matched.append(prepare_controlled_template_entry(plans, self.mapping, source_id))
                except (ValueError, Refused):
                    pass
            _need(len(matched) == 1, 'template_entry_scope_unsupported')
            entry_change = matched[0]
            self.entry_change = entry_change
            entry_ref = (self.review_id or uuid.uuid4().hex) + '-entry'
            entry_payload = encode_change(entry_change)
            entry_digest = await self.preparations.create(entry_ref, entry_payload)
            self._scope()
            from .native_discovery_inputs import async_observe_discovery_inputs
            from .native_configentry_binding import bind_source_consumer
            discovered = await async_observe_discovery_inputs(self.hass, guard=self._scope)
            bind_source_consumer(discovered, plans)
            self._scope()
        root = Path(self.hass.config.config_dir).resolve()
        provisional_homekit = ()
        if mixed_powercalc and homekit_plans:
            from .helper_transaction import prepare_helper
            provisional_homekit = tuple(prepare_helper(item.before, self.mapping) for item in homekit_plans)
        if mixed_powercalc:
            pc_candidate = build_candidate(pc_original, self.mapping, __version__,
                None if pc_energy is None else (energy_raw, pc_energy), mixed=True,
                source_ids=pc_sources, entity_names=self.entity_names, device_names=self.device_names,
                template_entry=entry_change, homekit_entries=provisional_homekit,
                owned_script=None if not owned_script else (owned_script[0], inventory.default_name))
        yaml = await _drained(self.hass.async_add_executor_job,
            lambda: plan_yaml(root, self.mapping, owned_script_services=owned_script,
                              yaml_dashboards=dashboard_routes))
        self._scope()
        if mixed_powercalc:
            from .powercalc_profile_inputs import async_add_powercalc_source_inputs
            yaml = await async_add_powercalc_source_inputs(self.hass, yaml, guard=self._scope)
            self._scope()
        if dashboard_routes:
            from .dashboard_yaml_semantics import async_qualify_registered_dashboard_yaml
            dashboard_yaml = await async_qualify_registered_dashboard_yaml(
                self.hass, dashboard_observed, yaml, self.mapping, guard=self._scope)
        if inventory is not None:
            inventory.check()
            service_audit.check()
            service_recipients.check()
        if not yaml.ready and any(issue.code == 'template_requires_reference_parser' for issue in yaml.issues):
            _need(False, 'template_requires_reference_parser')
        _need(yaml.ready, 'yaml_proposal_required')
        registry_only = not yaml.patches
        from .core_profile import status as core_status
        # A registry-only rename (no YAML uses the entity) is verified only by
        # the native validation and runtime readback of a qualified Core. On a
        # Core release that was never qualified (it borrows the closest older
        # profile) refuse it by name here, before any effect, instead of
        # failing a source pin after staging.
        _need(not registry_only or core_status()['core_qualified'], 'registry_only_profile_unqualified')
        try:
            if mixed_powercalc:
                _need(not registry_only, 'powercalc_yaml_effect_required')
                from .yaml_validation import async_validate_mixed_powercalc_template_sources
                bundle = await async_validate_mixed_powercalc_template_sources(
                    self.hass, yaml, self.mapping, root.parent, pc_candidate,
                    owned_script_services=owned_script, dashboard_yaml=dashboard_yaml,
                    dashboard_storage=dashboard_storage,
                    native_helpers=() if entry_change is None else ((entry_ref, entry_digest, entry_payload),))
            else:
                bundle = await async_validate_proposed_with_template_state_sources(
                    self.hass, yaml, self.mapping, root.parent, with_state_program=True,
                    registry_only_template=registry_only, with_dependent_program=bool(owned_script),
                    owned_script_services=owned_script, dashboard_yaml=dashboard_yaml,
                    dashboard_storage=dashboard_storage,
                    native_helpers=() if entry_change is None else ((entry_ref, entry_digest, entry_payload),))
        except ValueError as error:
            from .yaml_validation import YAMLValidationError
            if type(error) is YAMLValidationError and error.args == ('native_helpers_runtime_unsupported',):
                raise Refused('template_entry_scope_unsupported') from None
            if error.args == ('template_state_affected_unsupported_family',):
                raise Refused('template_state_server_affected_unsupported_family') from None
            raise
        if inventory is not None:
            inventory.check()
            service_audit.check()
            service_recipients.check()
        candidate_own = any(row.get('entity_id') in self.mapping
                            and row.get('platform') in ('template', 'automation', 'script')
                            for row in source_rows)
        unsupported_own = any(row.get('entity_id') in self.mapping
                              and (row.get('platform') == 'template' or
                                   row.get('platform') == 'script' and row.get('entity_id') not in owned_script)
                              for row in source_rows)
        controlled_reload = bool(not unsupported_own and (mixed_powercalc or
            set(bundle.receipt.changed_domains) & {'automation', 'script'}))
        _need(entry_change is None or controlled_reload, 'entry_controlled_reload_required')
        if (not controlled_reload and not owned_script and (bundle.receipt.changed_domains in
                (('script', 'template'), ('automation', 'template'), ('automation', 'script', 'template'))
                or candidate_own and bundle.receipt.changed_domains in
                (('script',), ('automation',), ('automation', 'script')))):
            # Both programs come from one extended checked invocation, with
            # exact ORIGINAL equality to the preceding legacy admission.
            extended = await async_validate_proposed_with_template_state_sources(
                self.hass, yaml, self.mapping, root.parent, with_state_program=True,
                with_dependent_program=True, dashboard_yaml=dashboard_yaml,
                dashboard_storage=dashboard_storage)
            _need((extended.receipt, extended.evidence, extended.original_sources,
                   extended.candidate_sources, extended.state_config_program)
                  == (bundle.receipt, bundle.evidence, bundle.original_sources,
                      bundle.candidate_sources, bundle.state_config_program),
                  'script_program_original_changed')
            bundle = extended
        self.receipt, self.evidence, self.program = bundle.receipt, bundle.evidence, bundle.state_config_program
        self._scope()
        domains = tuple(domain for domain in self.receipt.changed_domains if domain != 'powercalc')
        external_domains = set(domains) & {'homekit', 'utility_meter'}
        if homekit_refusal is not None or utility_refusal is not None:
            # The first bounded profile accepts one original Template program
            # with native HomeKit/Utility YAML, not a controlled PC/A/S reload.
            if (entry_change is not None or not external_domains
                    or set(domains) - {'automation', 'script', 'template', 'homekit', 'utility_meter'}
                    or 'template' not in domains
                    or bool(homekit_refusal) != ('homekit' in external_domains)
                    or bool(utility_refusal) != ('utility_meter' in external_domains)):
                raise homekit_refusal or utility_refusal
            from .yaml_transaction import _assert_external_state_scope
            _assert_external_state_scope(self.receipt, allow_powercalc=mixed_powercalc)
            if bundle.external_source_proof != tuple((domain, True) for domain in ('homekit', 'utility_meter')
                                                     if domain in external_domains):
                raise homekit_refusal or utility_refusal
        elif external_domains:
            raise Refused('external_yaml_native_consumer_unbound')
        selected_owners = [row for row in source_rows if row.get('entity_id') in self.mapping
                           and row.get('platform') in ('template', 'automation', 'script')]
        dependent_only = bool(domains) and 'template' not in domains and len(selected_owners) == 1
        if not controlled_reload and domains in (('script',), ('script', 'template')):
            from .native_script_config_transport import assert_idle_script_program_targets
            assert_idle_script_program_targets(self.hass, bundle.dependent_config_program)
        automation_prefix = not controlled_reload and domains in (('automation',), ('automation', 'script'),
                                        ('automation', 'template'), ('automation', 'script', 'template'))
        if automation_prefix:
            from .native_automation_config_transport import assert_idle_automation_program_targets
            assert_idle_automation_program_targets(self.hass, bundle.dependent_config_program)
        self.mixed_state = mixed_powercalc or domains not in ((), ('template',))
        mixed_source_names = (bool(self.entity_names) and not self.device_names
            and not set(self.entity_names) & set(self.mapping)
            and all(row.get('platform') not in ('automation', 'script')
                    for row in source_rows if row.get('entity_id') in self.entity_names))
        _need(not ((self.entity_names or self.device_names) and self.mixed_state)
              or controlled_reload or (dashboard_storage is not None and mixed_source_names),
              'selected_names_mixed_lifecycle_unsupported')
        if self.mixed_state:
            from .yaml_transaction import _assert_mixed_state_scope
            from .mixed_yaml_runtime import MixedYAMLConsumers
            if mixed_powercalc:
                from dataclasses import replace
                scoped = replace(self.receipt, changed_domains=tuple(domain for domain in domains if domain not in external_domains),
                    unsupported_domains=tuple(domain for domain in self.receipt.unsupported_domains
                                              if domain != 'powercalc' and domain not in external_domains),
                    runtime_expected=tuple(row for row in self.receipt.runtime_expected
                                           if row[0] not in ('powercalc', 'template.config_entries') and row[0] not in external_domains))
                if scoped.changed_domains not in ((), ('template',)):
                    _assert_mixed_state_scope(scoped, allow_dependent_only=True)
            elif not external_domains:
                if _dependent_automation_runtime_unavailable(self.receipt, controlled_reload):
                    raise Refused('controlled_automation_scope_unsupported')
                _assert_mixed_state_scope(self.receipt, allow_dependent_only=dependent_only or controlled_reload,
                                          allow_template_entry=entry_change is not None)
            self.consumers = await MixedYAMLConsumers.capture(self.hass, self.mapping, guard=self._scope,
                _powercalc_energy=pc_energy, _dashboard_effects=dashboard_storage is not None)
            self.consumers.allow_controlled_reload = controlled_reload
            self._scope()
        _need((domains == () and registry_only or ('template' in domains or dependent_only or controlled_reload) and not registry_only)
              and bundle.original_sources.source_matched
              and bundle.candidate_sources.sources.source_matched, 'modern_template_state_sources_required')
        bind_sources = (self.consumers.bind_prefix_sources if not controlled_reload and (domains in (('script',), ('script', 'template')) or automation_prefix)
                        else self.consumers.bind_sources)
        await bind_sources(self.receipt, self.evidence, guard=self._scope,
                           propagate_pending=getattr(self, '_preparing_review', False))
        self._scope()
        if controlled_reload and ('automation' in domains or (owned_script and self.hass.data.get('automation') is not None) or any(
                row.get('entity_id') in self.mapping and row.get('platform') == 'automation' for row in source_rows)):
            from .native_automation_transition import NativeAutomationTransition
            transition = None
            try:
                transition = NativeAutomationTransition(self.hass, allow_running=True)
                await transition.prepare_preserving_enabled()
                self._scope()
            except Refused:
                raise Refused('controlled_automation_scope_unsupported') from None
            finally:
                if transition is not None:
                    transition.close_preserving_enabled()
        if self.entity_names or self.device_names:
            # Bound runtime rows cover the entire automation/script inventory,
            # including sources unrelated to this operation.  A non-mixed plan
            # has no changed automation/script sources; admit only combined
            # ID/name updates for ordinary registry owners on that path.  The
            # prepared bridge below still binds each exact UUID and fields.
            combined_registry_names = (not self.mixed_state and not self.device_names
                and bool(self.entity_names) and set(self.entity_names) <= set(self.mapping)
                and all(len(hits := [row for row in source_rows
                                     if row.get('entity_id') == entity_id]) == 1
                        and hits[0].get('platform') not in ('template', 'automation', 'script')
                        for entity_id in self.mapping))
            # Registry-only ordinary owners leave A/S configuration and native
            # registrations unchanged. The existing full source/runtime sampler
            # continues to fence those peers through every registry transition.
            # Never admit an A/S-owned entity or a device containing one here.
            unchanged_device_peers = (registry_only and not self.mixed_state and bool(self.device_names)
                and set(self.entity_names) <= set(self.mapping)
                and all(row.get('platform') not in ('automation', 'script')
                        and row.get('entity_id', '').split('.', 1)[0] not in ('automation', 'script')
                        for row in source_rows if row.get('entity_id') in self.mapping
                        or row.get('device_id') in self.device_names))
            _need(controlled_reload or (self.mixed_state and dashboard_storage is not None and mixed_source_names)
                  or combined_registry_names or unchanged_device_peers or not self.consumers.runtime_sample[0],
                  'selected_names_dependent_lifecycle_unsupported')
        baseline = await async_capture_native_input_baseline(self.hass, self.receipt, guard=self._scope)
        self._review_baseline = baseline
        self._scope()
        pc_previous = pc_energy_physical = None
        pc_metadata = []
        if mixed_powercalc:
            _need(tuple((row.key, row.raw) for row in baseline.files) == pc_original,
                  'powercalc_original_changed')
            from .powercalc_source_binding import async_bind_powercalc_sources
            bound = await async_bind_powercalc_sources(self.hass, self.receipt, self.evidence,
                                                       self.powercalc_capture, guard=self._scope)
            if len(pc_sources) > 1:
                from .powercalc_multi_source import qualify_multi_entry_sources
                qualify_multi_entry_sources(pc_sources, bound.rows,
                    json.loads(next(row.raw for row in baseline.files
                                    if row.key == 'core.entity_registry'))['data']['entities'])
            from .powercalc_previous_state_original import async_capture_powercalc_previous_original
            pc_previous = await async_capture_powercalc_previous_original(
                self.hass, self.receipt, self.evidence, self.powercalc_capture, guard=self._scope,
                allow_live_progress=True)
            from .controlled_powercalc_population import qualify_population
            self.powercalc_population = qualify_population(self.hass, bound, self.mapping, pc_previous)
            if pc_energy is not None:
                from .powercalc_energy_receipts import _read_physical
                pc_energy_physical = await _drained(self.hass.async_add_executor_job, lambda: _read_physical(
                    self.receipt.config_root, pc_energy.before.file_identity,
                    pc_previous.root_identity, pc_previous.storage_identity))
                self._scope()
        documents = {f.key: json.loads(f.raw) for f in baseline.files}
        entries = documents['core.config_entries']['data']['entries']
        if entry_change is None:
            from .native_template_state_binding import check_constant_template_entries
            check_constant_template_entries(self.hass, self.mapping, entries)
        # Other native helper references also require their own lifecycle route.
        rows = documents['core.entity_registry']['data']['entities']
        if mixed_powercalc and self.receipt.version in ('2026.11.0', '2026.11.1', '2026.12.0b3', '2026.12.3'):
            from .powercalc_group_metadata import controlled_entry_change
            for item in plans:
                if item.before.get('domain') != 'powercalc':
                    continue
                metadata = controlled_entry_change(item.before, self.mapping)
                _need(metadata is not None or not item.changes and not item.markers,
                      'helper_dependency_unsupported')
                if metadata is not None:
                    pc_metadata.append(metadata)
        else:
            _need(not mixed_powercalc or _powercalc_group_helper_coverage(
                tuple(item for item in plans if item not in template_plans), rows, pc_previous, self.mapping),
                'helper_dependency_unsupported')
        bridge = NativeRegistryBridge(NativeRegistryIO(self.hass), self.recorder)
        registry = []
        bulk = {}
        entity_rows = {}
        for row in rows:
            entity_rows.setdefault(row['entity_id'], []).append(row)
        device_rows = documents['core.device_registry']['data']['devices']
        device_index = {}
        for row in device_rows:
            device_index.setdefault(row['id'], []).append(row)
        if not candidate_own and not mixed_powercalc and not external_domains:
            requests = []
            for old, new in sorted(self.mapping.items()):
                source = entity_rows.get(old, [])
                _need(len(source) == 1 and not entity_rows.get(new),
                      'source_uuid_required')
                fields = {'entity_id': new}
                if old in self.entity_names:
                    fields['name'] = self.entity_names[old]
                requests.append(('entity', source[0]['id'], fields))
            for entity_id, name in sorted(self.entity_names.items()):
                if entity_id in self.mapping:
                    continue
                source = entity_rows.get(entity_id, [])
                _need(len(source) == 1 and source[0]['platform'] not in ('automation', 'script'),
                      'selected_name_source_required')
                if source[0].get('name') != name:
                    requests.append(('entity', source[0]['id'], {'name': name}))
            for identity, name in sorted(self.device_names.items()):
                source = device_index.get(identity, [])
                _need(len(source) == 1, 'selected_device_source_required')
                if source[0].get('name_by_user') != name:
                    requests.append(('device', identity, {'name_by_user': name}))
            prepared_many = await bridge.prepare_many(requests, self._scope)
            self._scope()
            bulk = {(item.kind, item.identity): item for item in prepared_many}
        self._bulk_registry_preparation = bool(bulk)
        for old, new in sorted(self.mapping.items()):
            source = entity_rows.get(old, [])
            _need(len(source) == 1 and not entity_rows.get(new),
                  'source_uuid_required')
            fields = {'entity_id': new}
            if old in self.entity_names:
                fields['name'] = self.entity_names[old]
            if old in owned_script:
                _need(inventory is not None, 'own_script_inventory_required')
                inventory.check()
                service_audit.check()
                service_recipients.check()
            prepared = (bulk[('entity', source[0]['id'])] if bulk else
                        await bridge.prepare('entity', source[0]['id'], fields, self._scope))
            await _cooperative_scope(self._scope)
            if prepared.runtime_before_json and not registry_only:
                saved = json.loads(prepared.runtime_before_json)['entities'][prepared.identity]
                if not saved['active'] and saved['entry'] is not None and saved['entry']['state'] == 'loaded':
                    # Ask the existing planner about this source alone. A clean
                    # single-source plan proves the restored move has no YAML
                    # or registered-dashboard edits, even when other sources do.
                    scoped = await _drained(self.hass.async_add_executor_job,
                        lambda: plan_yaml(root, {old: new}, yaml_dashboards=dashboard_routes))
                    self._scope()
                    _need(scoped.ready and not scoped.patches,
                          'restored_source_dependent_lifecycle_unsupported')
            if mixed_powercalc and source[0].get('platform') == 'powercalc':
                from .powercalc_group_registry_preparation import prepare_group_registry
                from .powercalc_group_metadata import prepare_group_metadata
                from .helper_native import read_entry
                group = next((item for item in pc_previous.groups if item.entity_id == old
                              and item.registry_id == source[0]['id']), None)
                if self.receipt.version in ('2026.11.0', '2026.11.1', '2026.12.0b3', '2026.12.3'):
                    from .powercalc_group_registry_preparation import prepare_derived_registry
                    from .controlled_powercalc_composition import registry_population_kind
                    _need(registry_population_kind(
                        self.powercalc_population, old, source[0]['id'], self.receipt.version,
                    ) is not None, 'powercalc_owned_id_scope')
                    prepared = prepare_derived_registry(prepared)
                else:
                    _need(group is not None, 'powercalc_group_scope')
                    prepared = prepare_group_registry(prepared, group, self.receipt.version, controlled=True)
                    if source[0].get('config_entry_id') is not None:
                        pc_metadata.append(prepare_group_metadata(
                            read_entry(self.hass, source[0]['config_entry_id']), old, new))
            if old in owned_script:
                from .native_own_script_registry_preparation import own_script_registry_preparation
                service_audit.check()
                service_recipients.check()
                prepared = own_script_registry_preparation(prepared, inventory)
            registry.append(prepared)
        homekit_changes = ()
        if external_domains:
            from .helper_observers import RegistryMappingProof
            proofs = tuple(RegistryMappingProof(old, new, change.identity)
                           for change in registry for old, new in change.mapping.items())
            _need({(proof.old, proof.new) for proof in proofs} == set(self.mapping.items()),
                  'external_registry_proof_required')
            if homekit_refusal is not None:
                try:
                    from .native_homekit_yaml_binding import HomeKitYAMLBinding
                    from .native_homekit_helper_adapter import prepare_entries
                    self.homekit_yaml_binding = await HomeKitYAMLBinding.capture(
                        self.hass, self.mapping, self.receipt, proofs, guard=self._scope)
                    homekit_changes = prepare_entries(self.homekit_yaml_binding)
                    _need(not mixed_powercalc or (len(homekit_changes) == len(provisional_homekit)
                          and all(item in provisional_homekit for item in homekit_changes)),
                          'homekit_candidate_preparation_changed')
                    from .native_helper_lifecycle import native_helper_lifecycle_store
                    self.homekit_lifecycle_store = native_helper_lifecycle_store(self.hass, self.preparations)
                    await self.homekit_lifecycle_store.initialize()
                    self._scope()
                except (Refused, ValueError):
                    raise homekit_refusal from None
            if utility_refusal is not None:
                try:
                    from .native_utility_yaml_binding import prepare_utility_binding
                    self.utility_yaml_binding = await prepare_utility_binding(
                        self.hass, self.mapping, self.receipt, guard=self._scope)
                except (Refused, ValueError):
                    raise utility_refusal from None
        own_template = [change for change in registry if change.before.get('platform') == 'template']
        own_dependent = [change for change in registry if change.before.get('platform') in ('automation', 'script')]
        if own_template or own_dependent:
            _need(not (own_template and own_dependent)
                  and domains in ((), ('template',), ('script',), ('automation',), ('automation', 'script'),
                                  ('script', 'template'), ('automation', 'template'),
                                  ('automation', 'script', 'template'))
                  and (not self.entity_names or controlled_reload and not own_template
                       and set(self.entity_names) <= set(self.mapping))
                  and (mixed_powercalc or not self.device_names), 'own_entity_scope_unsupported')
            if own_template:
                from .native_own_id_this import qualify_template_own_changes
                qualify_template_own_changes(self.hass, registry, guard=self._scope)
            else:
                from .native_own_dependent_fence import qualify_dependent_own_changes
                qualify_dependent_own_changes(self.hass, own_dependent if mixed_powercalc else registry, guard=self._scope,
                                              native_readd=controlled_reload)
        for entity_id, name in sorted(self.entity_names.items()):
            if entity_id in self.mapping:
                continue
            source = entity_rows.get(entity_id, [])
            _need(len(source) == 1 and source[0]['platform'] not in ('automation', 'script'),
                  'selected_name_source_required')
            if source[0].get('name') != name:
                registry.append(bulk[('entity', source[0]['id'])] if bulk else
                                await bridge.prepare('entity', source[0]['id'], {'name': name}, self._scope))
                self._scope()
        for identity, name in sorted(self.device_names.items()):
            source = device_index.get(identity, [])
            _need(len(source) == 1, 'selected_device_source_required')
            if mixed_powercalc:
                _need(not any(row.get('device_id') == identity and row.get('platform') == 'powercalc'
                              for row in rows), 'powercalc_device_owner_unsupported')
            if source[0].get('name_by_user') != name:
                registry.append(bulk[('device', identity)] if bulk else
                                await bridge.prepare('device', identity, {'name_by_user': name}, self._scope))
                self._scope()
        if mixed_powercalc:
            from .native_template_state_yaml import capture_mixed_powercalc_yaml
            capture = capture_mixed_powercalc_yaml
        elif external_domains:
            from .native_external_yaml import capture_external_state_yaml
            capture = capture_external_state_yaml
        elif self.mixed_state:
            from .native_template_state_yaml import capture_mixed_template_state_yaml
            capture = capture_mixed_template_state_yaml
        else:
            capture = capture_template_state_yaml
        change = (None if registry_only else
                  await _drained(self.hass.async_add_executor_job, lambda: capture(bundle, yaml, self.mapping)))
        self._scope()
        _need(bool(registry), 'registry_change_required')
        self.registry_changes = tuple(registry)
        self.change = registry[-1] if registry_only else change
        own = self.review_id or uuid.uuid4().hex
        self.operation_id = 'template-yaml-' + (self.review_id or uuid.uuid4().hex)
        self.digests, steps = ({} if entry_change is None else {entry_ref: entry_digest}), []
        self.dashboard_changes = () if dashboard_storage is None else dashboard_storage.changes
        effects = ([('registry', c) for c in registry]
                   + ([] if entry_change is None else [('helpers', entry_change)])
                   + [('helpers', item) for item in homekit_changes]
                   + [('helpers', item) for item in pc_metadata]
                   + ([] if pc_energy is None else [('energy', pc_energy)])
                   + [('dashboard', c) for c in self.dashboard_changes]
                   + ([] if registry_only else [('yaml', change)]))
        for index, (adapter, item) in enumerate(effects):
            ref = entry_ref if item is entry_change else own + '-' + str(index)
            if item is not entry_change:
                self.digests[ref] = await self.preparations.create(ref, encode_change(item))
            await _cooperative_scope(self._scope)
            if adapter == 'dashboard':
                steps.append(Step(ref, adapter, item.before.dashboard.identity,
                                  item.before.revision, item.after_revision, ref))
            elif adapter == 'energy':
                steps.append(Step(ref, adapter, 'energy', item.before.revision, item.after_revision, ref))
            else:
                steps.append(Step(ref, adapter, item.identity, item.before_revision, item.after_revision, ref))
        from .native_template_state_binding import _StateRuntime, StateBindingPrefix, sample_state_bindings
        native = _StateRuntime(self.hass, state_program=self.program)
        await _drained(self.hass.async_add_executor_job, native.sources)
        self._scope()
        prefix = StateBindingPrefix(self.program.sha256, self.operation_id,
            'source-preflight', baseline.digest, frozenset(),
            tuple(sorted((c.identity, next(iter(c.mapping))) for c in self.registry_changes if c.mapping)),
            tuple(sorted(c.identity for c in self.registry_changes if c.kind == 'entity')),
            tuple(sorted(c.identity for c in self.registry_changes if c.kind == 'device')))
        if entry_change is not None:
            from .controlled_template_entry_witness import ControlledTemplateEntryWitness
            source = next(iter(entry_change.mapping))
            selected = [row for row in rows if row['entity_id'] == source]
            _need(len(selected) == 1, 'entry_source_uuid_required')
            self.entry_witness = ControlledTemplateEntryWitness(self.hass, entry_change,
                native.native, selected[0]['id'], guard=self._scope)
        observed = sample_state_bindings(native, self.program, prefix, 'original', documents,
                                         entry_witness=getattr(self, 'entry_witness', None))
        for change in self.registry_changes:
            if not change.mapping or not change.runtime_before_json:
                continue
            saved = json.loads(change.runtime_before_json)['entities'][change.identity]
            if not saved['active'] and saved['entry'] is not None and saved['entry']['state'] == 'loaded':
                _need(change.before.get('platform') not in ('template', 'automation', 'script')
                      and (not self.mixed_state or controlled_reload),
                      'restored_source_actor_unsupported')
                # The registry executes sorted mapping steps. Compare the sealed
                # SAME ORIGINAL program on the actual edge, even when earlier
                # sources have already moved. The reverse traverses this edge in
                # the opposite direction and therefore has the same empty image.
                source = next(iter(change.mapping))
                ordered = tuple(sorted(self.mapping))
                index = ordered.index(source)
                before = frozenset(ordered[:index])
                after = before | {source}
                _need(self.program.rows(before) == self.program.rows(after),
                      'restored_source_transition_unsupported')
                if not before:
                    transition = observed.transition_pairs(self.program, after)
                    _need(not any((transition.entities, transition.source_pairs, transition.configured_variables,
                                   transition.rendered_variables, transition.target_semantics, transition.action_pairs)),
                          'restored_source_transition_unsupported')
        # Registry and physical consumers retain their actual original IDs.
        physical = tuple(sorted((r.domain.removeprefix('template.'), r.source_key, r.entity.entity_id)
            for r in observed.rows if (r.domain, r.source_key) in self.program.physical_keys))
        consumer_ids = {r['entity_id']: r['entity_id']
            for r in rows if r['platform'] == 'template'}
        consumer_ids.update({entity_id: entity_id for _, _, entity_id in physical})
        if self.mixed_state:
            dependent_sample = (self.consumers.runtime_sample if not controlled_reload and (domains in (('script',), ('script', 'template')) or automation_prefix)
                                else self.consumers.phases.sample)
            consumer_ids.update({row.entity_id: row.entity_id for row in dependent_sample[0]})
        source_history = await self.history.capture(_registry_history_mapping(self.registry_changes))
        self._scope()
        consumer_history = await self.history.capture(consumer_ids)
        self._scope()
        script_prefix = not controlled_reload and self.receipt.changed_domains in (('script',), ('script', 'template'))
        from .controlled_powercalc_composition import ControlledPowercalcComposition
        composition_type = (ControlledPowercalcComposition if mixed_powercalc else
                            ExternalStateComposition if external_domains else
                            ControlledScriptComposition if controlled_reload and owned_script else
                            ControlledReloadEntryComposition if entry_change is not None else
                            ControlledReloadComposition if controlled_reload else
                            AutomationTemplateStateComposition if automation_prefix else
                            ScriptTemplateStateComposition if script_prefix else
                            MixedTemplateStateComposition if self.mixed_state else TemplateStateComposition)
        self.composition = composition_type(self.evidence, bundle.original_sources,
            bundle.candidate_sources, self.program, yaml, tuple(sorted(self.mapping.items())),
            tuple(sorted(self.digests.items())), source_history, consumer_history,
            self.program.sha256, physical,
            **({'dependent_config_program': bundle.dependent_config_program} if script_prefix or automation_prefix or controlled_reload and owned_script else {}),
            **({'external_source_proof': bundle.external_source_proof,
                **({} if mixed_powercalc else {'controlled_reload': controlled_reload})}
               if external_domains else {}),
            **({'previous': pc_previous, 'energy_original_physical': pc_energy_physical,
                'population': self.powercalc_population.descriptors} if mixed_powercalc else {}))
        from .native_template_yaml_server import _plain_idle_controlled, assert_controlled_trigger_scope
        # Review refuses a controlled plan whose ORIGINAL automation triggers
        # would observe the registry rename; apply and reverse recheck it.
        assert_controlled_trigger_scope(self, 'forward', idle=_plain_idle_controlled(self))
        inputs = await self.preparations.create_native_inputs(own + '-original', baseline,
            composition=self.composition, hass=self.hass, guard=self._scope)
        self._scope()
        scopes = ((('registry',) + (('helpers',) if pc_metadata or entry_change is not None or homekit_changes else ())
                   + (('energy',) if pc_energy else ())
                   + (('dashboard',) if dashboard_storage is not None else ()) + ('yaml',)) if mixed_powercalc else
                  ('registry', 'dashboard') if registry_only and dashboard_storage is not None else
                  ('registry', 'dashboard', 'yaml') if dashboard_storage is not None and not registry_only else
                  ('registry',) if registry_only else ('registry', 'yaml'))
        if (entry_change is not None or homekit_changes) and not mixed_powercalc:
            scopes = tuple(scope for scope in ('registry', 'helpers', 'dashboard', 'yaml')
                           if scope in scopes or scope == 'helpers')
        self.plan = Plan(own, scopes, scopes, tuple(steps), self.program.sha256, scopes, inputs)
        self.plan.validate()
        self.receipt_store = native_registry_receipt_store(self.hass, self.preparations)
        await self.receipt_store.initialize()
        self._scope()
        self.chain = await RegistryReceiptChain.start(self.receipt_store, self.operation_id,
            self.plan, self.receipt, self.digests, hass=self.hass, guard=self._scope)
        self._scope()
        if dashboard_storage is not None:
            await self._install_dashboard_fence()
        self._install()
        await self._common(False, initial=True)
        self._scope()


    def _composition_current(self, payload):
        from .native_template_state_composition import retain_state_composition
        binding = getattr(self, '_retained_state_composition', None)
        if binding is None:
            wire, check = retain_state_composition(self.composition, self.chain.baseline)
            binding = (self.composition, wire, check)
            self._retained_state_composition = binding
        _need(self.composition is binding[0], 'original_composition_replaced')
        binding[2]()
        return payload == binding[1]

    def _new_observer(self):
        from .native_template_state_yaml import NativeTemplateStateYAMLRuntimeReadback
        _need(type(self.composition) in (TemplateStateComposition, MixedTemplateStateComposition, ExternalStateComposition, ControlledReloadComposition, ControlledReloadEntryComposition, ControlledScriptComposition, ScriptTemplateStateComposition, AutomationTemplateStateComposition, ControlledPowercalcComposition), 'state_composition_required')
        self.program = self.composition.state_config_program
        if (type(self.composition) in (ControlledReloadEntryComposition, ControlledPowercalcComposition)
                or type(self.composition) is ControlledScriptComposition and 'helpers' in self.plan.required_scopes):
            from .native_template_entry_lifecycle import validate_preparations
            from .controlled_template_entry_witness import ControlledTemplateEntryWitness
            from .native_template_consumers import _Native
            changes = validate_preparations(self.preparations, self.plan, self.receipt, self.digests)
            _need(len(changes) <= 1 and (changes or type(self.composition) is ControlledPowercalcComposition),
                  'entry_preparation_required')
            if changes:
                self.entry_change = next(iter(changes.values()))
                source = next(iter(self.entry_change.mapping))
                docs = {item.key: json.loads(item.raw) for item in self.chain.baseline.files}
                source_rows = [row for row in docs['core.entity_registry']['data']['entities']
                               if row['entity_id'] == source]
                _need(len(source_rows) == 1, 'entry_source_uuid_required')
                self.entry_witness = ControlledTemplateEntryWitness(self.hass, self.entry_change,
                    _Native(self.hass), source_rows[0]['id'], guard=self._scope)
        if any(change.before.get('platform') == 'template' and change.mapping
               for change in self.registry_changes):
            _need(type(self.composition) in (TemplateStateComposition, ScriptTemplateStateComposition,
                                               AutomationTemplateStateComposition)
                  and self.receipt.changed_domains in ((), ('template',), ('script',), ('automation',),
                      ('automation', 'script'), ('script', 'template'),
                      ('automation', 'template'), ('automation', 'script', 'template')),
                  'own_template_scope_unsupported')
            from .native_own_id_this import qualify_template_own_changes
            self.own_template_admission = qualify_template_own_changes(
                self.hass, self.registry_changes, guard=self._scope)
        own_dependent = [change for change in self.registry_changes
                         if change.before.get('platform') in ('automation', 'script')]
        if own_dependent:
            direct_readd = type(self.composition) in (ControlledReloadComposition, ControlledReloadEntryComposition, ControlledScriptComposition, ControlledPowercalcComposition)
            _need(direct_readd or type(self.composition) in (TemplateStateComposition, ScriptTemplateStateComposition,
                                             AutomationTemplateStateComposition), 'own_dependent_profile_unsupported')
            from .native_own_dependent_fence import NativeOwnDependentFence, qualify_dependent_own_changes
            change = qualify_dependent_own_changes(self.hass, own_dependent if type(self.composition) is ControlledPowercalcComposition else self.registry_changes, guard=self._scope,
                                                   native_readd=direct_readd)
            if type(self.composition) in (ScriptTemplateStateComposition, AutomationTemplateStateComposition):
                from .dependent_config_binding import NativeDependentConfigReadback
                dependent = NativeDependentConfigReadback(self.hass, self.composition.dependent_config_program,
                    self.evidence, self.receipt, self.composition.yaml_plan,
                    owned_automation=getattr(self.consumers, 'owned_automation', None))
                sample = dependent.sample(self.chain, input_state=self.observation_state)
                initial = sample.registry_rows, (), sample.native_tokens
            else:
                from .yaml_source_binding import _runtime_rows_sample
                # A fresh inverse binds the accepted AFTER program; the sealed
                # receipt, not a new snapshot, supplies its expected projection.
                record = getattr(self, 'record', None)
                after = direct_readd and record is not None and record.direction == 'forward'
                projections = (tuple((domain, candidate) for domain, _, candidate in self.receipt.runtime_expected)
                               if after else ())
                script_moves = ()
                if after and is_controlled_script(self.composition):
                    script_moves = tuple(('script', old.split('.', 1)[1], new.split('.', 1)[1])
                                         for old, new in self.composition.mapping
                                         if old.startswith('script.') and new.startswith('script.'))
                initial = _runtime_rows_sample(self.hass, self.evidence,
                    self.chain.accepted_documents()['core.entity_registry']['data']['entities'],
                    expected_projections=projections,
                    owned_automation=getattr(self.consumers, 'owned_automation', None),
                    source_key_moves=script_moves)
            self.own_dependent_fence = NativeOwnDependentFence(self, change, initial, native_readd=direct_readd)
            self.consumers.own_fence = self.own_dependent_fence
            phases = getattr(self.consumers, 'phases', None)
            if is_controlled_script(self.composition) and phases is not None:
                from .controlled_script_phases import ControlledScriptPhases
                self.consumers.phases = ControlledScriptPhases(self, self.consumers.observed,
                    position=Position.AFTER if after else Position.BEFORE)
            elif direct_readd and phases is not None:
                phases.own_fence = self.own_dependent_fence
                phases.check()
            from .native_own_dependent_fence import NativeOwnDependentAdmission
            self.own_record_admission = NativeOwnDependentAdmission(self.own_dependent_fence)
            self.own_record_head = self.observation_state.head
        if type(self.composition) in (ScriptTemplateStateComposition, AutomationTemplateStateComposition):
            self.consumers.bind_prefix_phases(self)
        _need(self.composition.mapping == tuple(sorted(self.mapping.items())), 'original_mapping_changed')
        if not self.receipt.proposed_files:
            from .native_own_id_registry_readback import NativeOwnIDRegistryReadback
            return NativeOwnIDRegistryReadback(self.hass, self.chain, self.composition, guard=self._scope)
        if type(self.composition) in (MixedTemplateStateComposition, ExternalStateComposition, ControlledReloadComposition, ControlledReloadEntryComposition, ControlledScriptComposition, ScriptTemplateStateComposition, AutomationTemplateStateComposition, ControlledPowercalcComposition):
            from .native_template_mixed_state_yaml import NativeMixedTemplateStateYAMLRuntimeReadback
            return NativeMixedTemplateStateYAMLRuntimeReadback(self.hass, self.chain,
                self.composition, self.consumers, guard=self._scope,
                entry_witness=getattr(self, 'entry_witness', None))
        return NativeTemplateStateYAMLRuntimeReadback(self.hass, self.chain,
                                                     self.composition, guard=self._scope)

    async def _common(self, rollback, *, initial=False):
        try:
            return await self._check_common(rollback, initial=initial)
        except Exception as error:
            from .native_input_baseline import NativeInputWritePending
            from .native_discovery_inputs import DiscoveryNativeWritePending
            if initial and getattr(self, '_preparing_review', False) and isinstance(
                    error, (NativeInputWritePending, DiscoveryNativeWritePending)):
                logging.getLogger(__name__).warning('Native Store pending during pre-review initial readback')
            from .yaml_validation_worker import _checker_diagnostic
            logging.getLogger(__name__).warning('Migration state verification unavailable: %s',
                                               _checker_diagnostic(error))
            raise

    async def _check_common(self, rollback, *, initial=False):
        from .native_registry import NativeRegistryBridge, NativeRegistryIO
        from .native_template_state_binding import async_observe_accepted_state_bindings
        wanted = Position.BEFORE if rollback or initial else Position.AFTER
        bridge = NativeRegistryBridge(NativeRegistryIO(self.hass), self.recorder,
                                       native_images=self.chain.accepted_documents)
        if initial and getattr(self, '_bulk_registry_preparation', False):
            await bridge.inspect_many_before(self.registry_changes, self._scope)
            self._scope()
        else:
            for change in self.registry_changes:
                actual = await bridge.inspect(change)
                self._scope()
                if actual.position != wanted.value:
                    _log_registry_mismatch(actual, wanted)
                _need(actual.position == wanted.value, 'source_identity_or_history_changed')
        state = self.chain.reconstruct_inputs()
        if initial and getattr(self, '_preparing_review', False):
            position = await self.observer.position_at_inputs(
                self.change, state, propagate_pending=True, pre_review=True)
        else:
            position = await self.observer.position_at_inputs(self.change, state)
        # Let HA service timers and sockets before the next full graph check.
        # Scope and the runtime witness are revalidated immediately afterwards.
        await asyncio.sleep(0.001)
        self._scope()
        _need(position is wanted, 'runtime_unconfirmed')
        witness = self.observer.runtime_check(wanted)
        if type(self.composition) in (MixedTemplateStateComposition, ExternalStateComposition, ControlledReloadComposition, ControlledReloadEntryComposition, ControlledScriptComposition, ScriptTemplateStateComposition, AutomationTemplateStateComposition, ControlledPowercalcComposition):
            self.observer.assert_dependents_position(wanted)
        actual = await async_observe_accepted_state_bindings(self.hass, self.chain,
            self.program, guard=self._scope, input_state=state,
            entry_witness=getattr(self, 'entry_witness', None))
        self._scope()
        expected_active = frozenset() if rollback or initial else frozenset(self.mapping)
        _need(actual.prefix.active == expected_active
              and actual.yaml_position == ('original' if rollback or initial or not self.receipt.proposed_files else 'proposed'),
              'terminal_prefix_unconfirmed')
        expected = self.observer.identities_at(actual.prefix.active)
        _need(all((r.entity.entity_id, r.registry_id) in expected for r in actual.rows),
              'consumer_identity_changed')
        if hasattr(self, 'dashboard_phase'):
            await self.dashboard_phase.verify_yaml(state, self.composition.yaml_plan, self.mapping,
                self.change if self.receipt.proposed_files else None,
                original=rollback or initial, guard=self._scope)
        await self._final_history(state, witness,
            pre_review=initial and getattr(self, '_preparing_review', False))
        return True

    async def _full(self, rollback):
        try:
            return await self._check_full(rollback)
        except Exception as error:
            from .yaml_validation_worker import _checker_diagnostic
            logging.getLogger(__name__).warning('Migration final verification unavailable: %s',
                                               _checker_diagnostic(error))
            raise

    async def _check_full(self, rollback):
        from .native_candidate_validation import (
            async_revalidate_accepted_template_state_candidate, private_candidate_scratch)
        await self._common(rollback)
        async with self.locks.hold(self._scope):
            with private_candidate_scratch(self.receipt.config_root) as scratch:
                proof = await async_revalidate_accepted_template_state_candidate(self.hass,
                    self.chain, self.journal.load, scratch, self._scope)
            self._scope()
            _need(proof.fingerprint == self.plan.fingerprint
                  and proof.head == self.chain.reconstruct_inputs().head
                  and proof.direction == ('rollback' if rollback else 'forward')
                  and proof.source_program_sha256 == self.program.sha256, 'candidate_unconfirmed')
        await self._common(rollback)
        if type(self.composition) is ControlledPowercalcComposition:
            from .native_powercalc_accepted_consumers import async_observe_accepted_powercalc_consumers
            from .powercalc_runtime_observer import capture_powercalc_runtime
            captured = capture_powercalc_runtime(self.hass, guard=self._scope)
            actual = await async_observe_accepted_powercalc_consumers(
                self.hass, self.chain, self.evidence, captured, guard=self._scope)
            expected = (self.composition.population if rollback else tuple(sorted(
                (self.mapping.get(name, name), uid, kind)
                for name, uid, kind in self.composition.population)))
            _need(tuple(sorted((row.entity_id, row.registry_id, row.relation_kind)
                               for row in actual.rows)) == expected, 'powercalc_runtime_graph_changed')
        return True

    def _coordinator(self):
        from homeassistant.core import Context
        from .native_registry import NativeRegistryBridge, NativeRegistryIO
        from .native_registry_transaction import ReceiptedRegistryTransactionAdapter
        from .native_template_state_yaml import (ReceiptedTemplateStateYAMLTransactionAdapter,
                                                 compose_template_state_yaml_coordinator)
        resolver = lambda ref: decode_change(self.preparations.resolve(ref, self.digests[ref]))
        controlled = type(self.composition) is ControlledPowercalcComposition
        handoff = None
        if controlled:
            from .controlled_powercalc_handoff import ControlledPowercalcHandoff
            handoff = ControlledPowercalcHandoff(self, self.powercalc_population)
            if getattr(self, 'powercalc_prefix_recovery', False):
                from .native_registry_receipts import _event_id
                from .powercalc_pss_handoff import _snapshot
                from .controlled_powercalc_handoff import _native_restore_rows
                from homeassistant.helpers.restore_state import DATA_RESTORE_STATE
                key = _event_id(['controlled_pc_population', self.chain.root_id, 'forward', 'receipt'])
                saved = self.chain.store.read(key)
                _need(saved is not None and getattr(self, 'prefix_store_receipt', None) is not None,
                      'prefix_store_receipt_required')
                handoff.receipt, handoff.direction, handoff.prefix_inverse = (key, saved['digest']), 'rollback', True
                handoff.entries = tuple(self.hass.config_entries.async_entries('powercalc'))
                handoff.pss_expected = _snapshot(self.hass.data['powercalc_group_storage'])
                handoff.restore_expected = _native_restore_rows(self.hass.data[DATA_RESTORE_STATE])
                handoff.require_inactive()
        io = NativeRegistryIO(self.hass)
        def runtime_probe(change, target):
            if (controlled and handoff.receipt is not None and handoff.setup_reference is None
                    and change.kind == 'entity' and change.before.get('platform') == 'powercalc'):
                from homeassistant.const import STATE_UNAVAILABLE
                from .native_helper_placeholder_effect import _attrs, _state_shape
                handoff.require_inactive()
                row = io.registries['entity'].async_get(target['entity_id'])
                state = self.hass.states.get(target['entity_id'])
                if row is None or row.id != change.identity or state is None or state.state != STATE_UNAVAILABLE:
                    return False
                if change.mapping:
                    other = change.after if target == change.before else change.before
                    if self.hass.states.get(other['entity_id']) is not None:
                        return False
                try:
                    _state_shape(state.as_dict_json.decode(), target['entity_id'],
                                 _attrs(row, self.chain.version, self.hass))
                except Exception:
                    return False
                return True
            return io.runtime(change, target, expected_documents=self.chain.accepted_documents())
        bridge = NativeRegistryBridge(io, self.recorder, runtime_probe=runtime_probe,
                                      native_images=self.chain.accepted_documents,
                                      automation_transition=getattr(self, 'controlled_automation', None))
        registry = ReceiptedRegistryTransactionAdapter(bridge, resolver, self.chain, self._observe,
            self.journal.load, self._scope, full_verify=lambda _: self._common(False),
            full_verify_rollback=lambda _: self._common(True))
        registry.bind_template_state_root(self)
        if controlled:
            registry.bind_controlled_powercalc(handoff)
        own_admission = getattr(self, 'own_record_admission', None)
        template_admission = getattr(self, 'template_record_admission', None)
        trace_admission = getattr(self, 'trace_record_admission', ())
        phase_admission = (self.consumers.phases.admit_record
                           if type(self.composition) in (ScriptTemplateStateComposition, AutomationTemplateStateComposition)
                           else None)
        def admit(direction):
            if template_admission is not None:
                template_admission.check_review()
            for proof in trace_admission:
                proof.check_review()
            if phase_admission is not None:
                phase_admission(direction)
            if own_admission is not None:
                own_admission.check()
        record_admission = (admit if own_admission is not None or template_admission is not None
                            or phase_admission is not None or trace_admission else None)
        if not self.receipt.proposed_files:
            from .transaction import Coordinator
            registry.full_verify = lambda _: self._full(False)
            registry.full_verify_rollback = lambda _: self._full(True)
            adapters = {'registry': _utility_registry_adapter(self, registry, resolver, controlled)}
            if hasattr(self, 'dashboard_phase'):
                from .dashboard_transaction import ReceiptedDashboardAdapter
                adapters['dashboard'] = ReceiptedDashboardAdapter(
                    self.dashboard_phase.native, self.dashboard_phase, self.chain,
                    self.journal.load, self._scope, lambda _: self._common(False),
                    lambda _: self._common(True))
            return Coordinator(adapters, self.journal, self._scope,
                               required_scopes=self.plan.required_scopes, record_admission=record_admission)
        adapter_type, compose = ReceiptedTemplateStateYAMLTransactionAdapter, compose_template_state_yaml_coordinator
        if type(self.composition) in (MixedTemplateStateComposition, ExternalStateComposition, ControlledReloadComposition, ControlledReloadEntryComposition, ControlledScriptComposition, ScriptTemplateStateComposition, AutomationTemplateStateComposition, ControlledPowercalcComposition):
            from .native_template_mixed_state_yaml import (ReceiptedMixedTemplateStateYAMLTransactionAdapter,
                compose_mixed_template_state_yaml_coordinator)
            adapter_type, compose = ReceiptedMixedTemplateStateYAMLTransactionAdapter, compose_mixed_template_state_yaml_coordinator
        if controlled:
            from .native_template_mixed_state_yaml import ReceiptedControlledPowercalcYAMLAdapter
            adapter_type = ReceiptedControlledPowercalcYAMLAdapter
        yaml = adapter_type(self.hass, resolver, self.locks,
            self.observer, self.chain, self._observe, self.journal.load, self._scope, context=Context(),
            full_verify=lambda _: self._full(False), full_verify_rollback=lambda _: self._full(True),
            **({'handoff': handoff} if controlled else {}))
        admission = {} if record_admission is None else {'record_admission': record_admission}
        adapters = {'registry': _utility_registry_adapter(self, registry, resolver, controlled), 'yaml': yaml}
        if (type(self.composition) is ControlledReloadEntryComposition
                or type(self.composition) is ControlledScriptComposition and 'helpers' in self.plan.required_scopes):
            from .controlled_template_entry_adapter import create_adapter
            adapters['helpers'] = create_adapter(self, resolver)
        homekit_binding = getattr(self, 'homekit_yaml_binding', None)
        homekit_helper = None
        if homekit_binding is not None:
            _need('helpers' in self.plan.required_scopes, 'homekit_helper_scope_required')
            from .native_homekit_helper_adapter import create_adapter
            homekit_helper = create_adapter(self, resolver, homekit_binding,
                                             getattr(self, 'homekit_lease', None))
        if controlled and 'helpers' in self.plan.required_scopes:
            from .controlled_powercalc_helper import ControlledPowercalcHelperAdapter, ControlledMixedHelperAdapter
            powercalc_helper = ControlledPowercalcHelperAdapter(self, handoff, resolver)
            template_helper = None
            if getattr(self, 'entry_change', None) is not None:
                from .controlled_template_entry_adapter import create_adapter
                template_helper = create_adapter(self, resolver)
            adapters['helpers'] = (ControlledMixedHelperAdapter(resolver, powercalc_helper, template_helper,
                                                                 homekit=homekit_helper)
                                   if template_helper is not None or homekit_helper is not None else powercalc_helper)
        elif homekit_helper is not None:
            _need('helpers' not in adapters, 'homekit_mixed_helper_scope_unsupported')
            adapters['helpers'] = homekit_helper
        if controlled and 'energy' in self.plan.required_scopes:
            from .powercalc_energy_transaction import ReceiptedPowercalcEnergyAdapter
            _need(hasattr(self, 'native_energy'), 'powercalc_energy_not_bound')
            adapters['energy'] = ReceiptedPowercalcEnergyAdapter(self.native_energy, handoff,
                self.journal.load, lambda _: self._full(False), lambda _: self._full(True))
        if hasattr(self, 'dashboard_phase'):
            from .dashboard_transaction import ReceiptedDashboardAdapter
            adapters['dashboard'] = ReceiptedDashboardAdapter(
                self.dashboard_phase.native, self.dashboard_phase, self.chain,
                self.journal.load, self._scope, lambda _: self._common(False),
                lambda _: self._common(True))
        if is_controlled_script(self.composition) and not controlled:
            admission['rollback_order'] = self.chain._script_reverse_order
        coordinator = compose(adapters, self.journal, self._scope,
            required_scopes=self.plan.required_scopes, **admission)
        if controlled:
            from .controlled_powercalc_driver import attach, inverse
            coordinator = attach(coordinator, handoff)
            self.powercalc_handoff = handoff
            if getattr(self, 'powercalc_prefix_recovery', False):
                from .controlled_powercalc_prefix_driver import prefix_inverse
                coordinator = prefix_inverse(coordinator, self, handoff)
            elif hasattr(self, 'record'):
                coordinator = inverse(coordinator, self, handoff)
        return coordinator
