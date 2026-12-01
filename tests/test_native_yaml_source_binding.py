"""Actual ORIGINAL source/native/runtime bijection; no user actions executed."""
import importlib
import unittest

import test_native_helper_quiescence as fixture


@unittest.skipUnless(fixture.fixtures.HAS_HA, 'native HA dependencies required')
class NativeYAMLSourceBindingTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixture.NativeHelperQuiescenceTests.asyncSetUp
    _before_start = fixture.NativeHelperQuiescenceTests._before_start
    _flush_documents = fixture.NativeHelperQuiescenceTests._flush_documents

    async def prepare(self, *, foreign_runtime=False, duplicate=False, registry_state=None):
        from homeassistant.config import async_hass_config_yaml
        from homeassistant.setup import async_setup_component
        hass, root = self.f.hass, self.f.root
        (root / 'scripts').mkdir()
        (root / 'configuration.yaml').write_text('script: !include_dir_merge_named scripts\n')
        (root / 'scripts/one.yaml').write_text('source_probe:\n  sequence:\n    - variables:\n        sample: "{{ states(\'sensor.original\') }}"\n')
        if duplicate:
            (root / 'scripts/two.yaml').write_bytes((root / 'scripts/one.yaml').read_bytes())
        if registry_state:
            from homeassistant.helpers import entity_registry as er
            entry = self.f.entity.async_get_or_create('script', 'script', 'source_probe')
            if registry_state == 'renamed':
                self.f.entity.async_update_entity(entry.entity_id,
                    new_entity_id='script.user_renamed_source')
            else:
                self.f.entity.async_update_entity(entry.entity_id, disabled_by=er.RegistryEntryDisabler.USER)
        config = await async_hass_config_yaml(hass)
        if foreign_runtime:
            config['script']['source_probe']['sequence'] = [{'variables': {'sample': 'foreign'}}]
        self.assertTrue(await async_setup_component(hass, 'script', config))
        await hass.async_block_till_done()
        await self._flush_documents(initialize=True)
        planner = importlib.import_module(fixture.fixtures.PACKAGE + '.yaml_plan')
        plan = planner.plan_yaml(root, {'sensor.original': 'sensor.changed'})
        self.assertTrue(plan.ready, plan.issues)
        validation = importlib.import_module(fixture.fixtures.PACKAGE + '.yaml_validation')
        receipt, evidence = await validation.async_validate_proposed_with_sources(
            hass, plan, root.parent)
        return receipt, evidence

    async def test_same_original_checker_binds_all_script_keys_and_runtime_without_actions(self):
        receipt, evidence = await self.prepare()
        binding = importlib.import_module(fixture.fixtures.PACKAGE + '.yaml_source_binding')
        self.assertEqual(evidence.ledger.keys_for_native_projection('script'), ('source_probe',))
        self.assertEqual(evidence.ledger.keys_for_native_projection('automation'), ())
        before = next(row[1] for row in receipt.runtime_expected if row[0] == 'script')
        self.assertEqual(evidence.domain_projection('script'), before)
        result = await binding.async_bind_original_runtime(self.f.hass, receipt, evidence,
                                                          guard=lambda: None)
        self.assertTrue(result.verified)
        self.assertEqual([(row.domain, row.native_key, row.disposition) for row in result.rows],
                         [('script', 'source_probe', 'loaded')])
        self.assertFalse(result.blockers)
        self.assertFalse(result.migration_ready)

    async def test_three_idless_peers_bind_without_registry_and_detect_live_drift(self):
        from homeassistant.config import async_hass_config_yaml
        from homeassistant.setup import async_setup_component
        from homeassistant.helpers.entity_component import DATA_INSTANCES
        hass, root = self.f.hass, self.f.root
        (root / 'configuration.yaml').write_text('''script:
  probe: {sequence: []}
template:
  - sensor:
      - unique_id: idless_probe_source
        name: Idless probe source
        state: "{{ states('sensor.original') }}"
automation:
  - alias: Idless one
    initial_state: false
    triggers: []
    actions:
      - action: script.probe
  - alias: Idless two
    initial_state: false
    triggers: []
    actions: []
  - alias: Idless three
    initial_state: false
    triggers: []
    actions: []
''')
        config = await async_hass_config_yaml(hass)
        self.assertTrue(await async_setup_component(hass, 'script', config))
        self.assertTrue(await async_setup_component(hass, 'automation', config))
        await hass.async_block_till_done()
        await self._flush_documents(initialize=True)
        package = fixture.fixtures.PACKAGE
        planner = importlib.import_module(package + '.yaml_plan')
        validate = importlib.import_module(package + '.yaml_validation')
        binding = importlib.import_module(package + '.yaml_source_binding')
        plan = planner.plan_yaml(root, {'sensor.original': 'sensor.changed'})
        self.assertTrue(plan.ready, plan.issues)
        result = await validate.async_validate_proposed_with_template_state_sources(
            hass, plan, {'sensor.original': 'sensor.changed'}, root.parent, with_state_program=True)
        receipt, evidence = result.receipt, result.evidence
        sample = await binding.async_bind_original_runtime(hass, receipt, evidence, guard=lambda: None)
        self.assertTrue(sample.verified, sample.blockers)
        peers = [row for row in sample.rows if row.domain == 'automation']
        self.assertEqual(len(peers), 3)
        self.assertTrue(all(row.registry_id == '' and row.disposition == 'loaded' for row in peers))
        entity = next(iter(hass.data[DATA_INSTANCES]['automation'].entities))
        original = entity.raw_config
        entity.raw_config = dict(original, alias='foreign')
        try:
            changed = await binding.async_bind_original_runtime(hass, receipt, evidence, guard=lambda: None)
            self.assertFalse(changed.verified)
        finally:
            entity.raw_config = original
        self.assertEqual((await binding.async_bind_original_runtime(
            hass, receipt, evidence, guard=lambda: None)).tokens, sample.tokens)
        other = next(item for item in hass.data[DATA_INSTANCES]['automation'].entities if item is not entity)
        script = entity.action_script
        entity.action_script = other.action_script
        try:
            changed = await binding.async_bind_original_runtime(hass, receipt, evidence, guard=lambda: None)
            self.assertFalse(changed.verified)
        finally:
            entity.action_script = script
        platform = entity.platform
        import copy
        platform.entities[entity.entity_id] = copy.copy(entity)
        try:
            stale = await binding.async_bind_original_runtime(hass, receipt, evidence, guard=lambda: None)
            self.assertFalse(stale.verified)
        finally:
            platform.entities[entity.entity_id] = entity
        removed = platform.entities.pop(entity.entity_id)
        try:
            missing = await binding.async_bind_original_runtime(hass, receipt, evidence, guard=lambda: None)
            self.assertFalse(missing.verified)
        finally:
            platform.entities[entity.entity_id] = removed
        observer = importlib.import_module(package + '.yaml_runtime_observer').NativeYAMLRuntimeReadback(hass)
        worker = importlib.import_module(package + '.yaml_validation_worker')
        before = {domain: worker._normal(observer._projection(domain)[0])
                  for domain in ('automation', 'script')}
        after = copy.deepcopy(before)
        after['script'][0][1] = {'$map': [['foreign', True]]}
        transport = importlib.import_module(package + '.native_automation_config_transport')
        refused = importlib.import_module(package + '.transaction').Refused
        with self.assertRaisesRegex(refused, 'automation_idless_affected_unsupported'):
            transport._call_scope(hass, before, after)

    async def test_valid_source_cannot_bless_foreign_runtime_body(self):
        receipt, evidence = await self.prepare(foreign_runtime=True)
        binding = importlib.import_module(fixture.fixtures.PACKAGE + '.yaml_source_binding')
        result = await binding.async_bind_original_runtime(self.f.hass, receipt, evidence,
                                                          guard=lambda: None)
        self.assertFalse(result.verified)
        self.assertIn('runtime_source_projection_mismatch', result.blockers)

    async def test_native_loader_shadowing_keeps_duplicate_source_blocker(self):
        receipt, evidence = await self.prepare(duplicate=True)
        binding = importlib.import_module(fixture.fixtures.PACKAGE + '.yaml_source_binding')
        self.assertEqual(len(evidence.ledger.definitions), 2)
        self.assertTrue(evidence.ledger.findings)
        result = await binding.async_bind_original_runtime(self.f.hass, receipt, evidence,
                                                          guard=lambda: None)
        self.assertFalse(result.verified)
        self.assertIn('runtime_source_inventory_unverified', result.blockers)

    async def test_native_limit_is_not_reported_as_source_change(self):
        from unittest.mock import patch
        receipt, evidence = await self.prepare()
        package = fixture.fixtures.PACKAGE
        binding = importlib.import_module(package + '.yaml_source_binding')
        native = importlib.import_module(package + '.native_input_baseline')
        with patch.object(native._Managers, '_canonical_documents',
                          side_effect=native.NativeInputBaselineError('native_input_limit')):
            result = await binding.async_bind_original_runtime(self.f.hass, receipt, evidence,
                                                              guard=lambda: None)
        self.assertEqual(result.blockers, ('native_input_limit',))
        self.assertFalse(result.verified)

    async def test_incomplete_or_duplicate_native_observation_cannot_bind_original(self):
        from dataclasses import replace
        from unittest.mock import patch
        receipt, evidence = await self.prepare()
        package = fixture.fixtures.PACKAGE
        binding = importlib.import_module(package + '.yaml_source_binding')
        discovery = importlib.import_module(package + '.native_discovery_inputs')
        observe = discovery.async_observe_discovery_inputs
        for variant in ('missing_device', 'duplicate_entity'):
            async def altered(*args, **kwargs):
                original = await observe(*args, **kwargs)
                files = list(original.files)
                device = next(i for i, row in enumerate(files) if row.key == 'core.device_registry')
                if variant == 'missing_device':
                    files.pop(device)
                else:
                    files[device] = files[0]
                return replace(original, files=tuple(files))
            with self.subTest(variant=variant), patch.object(discovery, 'async_observe_discovery_inputs', altered):
                result = await binding.async_bind_original_runtime(self.f.hass, receipt, evidence,
                                                                  guard=lambda: None)
            self.assertEqual(result.blockers, ('runtime_source_inputs_changed',))
            self.assertFalse(result.verified)

    async def test_late_source_edit_and_revoked_guard_do_not_rebase_evidence(self):
        receipt, evidence = await self.prepare()
        binding = importlib.import_module(fixture.fixtures.PACKAGE + '.yaml_source_binding')
        path = self.f.root / 'scripts/one.yaml'
        path.write_text(path.read_text() + '# foreign edit\n')
        result = await binding.async_bind_original_runtime(self.f.hass, receipt, evidence,
                                                          guard=lambda: None)
        self.assertFalse(result.verified)
        self.assertIn('runtime_source_inputs_changed', result.blockers)
        def revoked():
            raise PermissionError('revoked')
        with self.assertRaises(PermissionError):
            await binding.async_bind_original_runtime(self.f.hass, receipt, evidence, guard=revoked)

    async def test_user_renamed_registry_id_binds_original_source_key_and_uuid(self):
        receipt, evidence = await self.prepare(registry_state='renamed')
        binding = importlib.import_module(fixture.fixtures.PACKAGE + '.yaml_source_binding')
        result = await binding.async_bind_original_runtime(self.f.hass, receipt, evidence,
                                                          guard=lambda: None)
        self.assertTrue(result.verified, result.blockers)
        row, = result.rows
        self.assertEqual((row.native_key, row.entity_id),
                         ('source_probe', 'script.user_renamed_source'))
        self.assertEqual(row.registry_id, self.f.entity.async_get(row.entity_id).id)

    async def test_registry_disabled_definition_is_visible_and_remains_unverified(self):
        receipt, evidence = await self.prepare(registry_state='disabled')
        binding = importlib.import_module(fixture.fixtures.PACKAGE + '.yaml_source_binding')
        result = await binding.async_bind_original_runtime(self.f.hass, receipt, evidence,
                                                          guard=lambda: None)
        self.assertFalse(result.verified)
        self.assertIn('runtime_source_disabled_entry_unverified', result.blockers)
        self.assertEqual([(row.native_key, row.disposition) for row in result.rows],
                         [('source_probe', 'registry_disabled')])

    async def test_edit_in_last_source_await_is_not_accepted_as_new_original(self):
        from unittest.mock import patch
        receipt, evidence = await self.prepare()
        binding = importlib.import_module(fixture.fixtures.PACKAGE + '.yaml_source_binding')
        validation = importlib.import_module(fixture.fixtures.PACKAGE + '.yaml_validation')
        original = validation._settled_executor
        calls = 0
        path = self.f.root / 'scripts/one.yaml'
        async def edit_before_final(*args):
            nonlocal calls
            calls += 1
            if calls == 2:
                path.write_text(path.read_text() + '# late foreign edit\n')
            return await original(*args)
        with patch.object(validation, '_settled_executor', edit_before_final):
            result = await binding.async_bind_original_runtime(self.f.hass, receipt, evidence,
                                                              guard=lambda: None)
        self.assertFalse(result.verified)
        self.assertTrue(result.blockers)
        self.assertTrue(path.read_text().endswith('# late foreign edit\n'))


    async def compiled_sample(self):
        receipt, evidence = await self.prepare()
        binding = importlib.import_module(fixture.fixtures.PACKAGE + '.yaml_source_binding')
        discovery = importlib.import_module(fixture.fixtures.PACKAGE + '.native_discovery_inputs')
        observed = await discovery.async_observe_discovery_inputs(self.f.hass, guard=lambda: None)
        sampler = binding._RuntimeSourceSampler.bind(evidence, observed)
        expected = binding._runtime_sample(self.f.hass, evidence, observed)
        self.assertFalse(expected[1])
        self.assertEqual(sampler.sample(self.f.hass, evidence, observed), expected)
        return binding, evidence, observed, sampler, expected

    async def test_compiled_nonempty_native_sample_does_not_reparse_full_manager_image(self):
        import json
        from unittest.mock import patch
        binding, evidence, observed, sampler, expected = await self.compiled_sample()
        native = next(row for row in observed.files if row.key == 'core.entity_registry')
        self.assertTrue(sampler._rows, 'actual loaded script must populate the corpus')
        actual_loads, parsed = json.loads, []
        def loads(value, *args, **kwargs):
            self.assertIsNot(value, native.manager_json, 'guard reparsed full manager image')
            if any(value is row for row in sampler._rows):
                parsed.append(value)
            return actual_loads(value, *args, **kwargs)
        with patch.object(json, 'loads', loads):
            for _ in range(2):
                self.assertEqual(sampler.sample(self.f.hass, evidence, observed), expected)
        self.assertEqual(len(parsed), 2 * len(sampler._rows))

    async def test_compiled_sample_still_observes_actual_live_registry_rename(self):
        binding, evidence, observed, sampler, _ = await self.compiled_sample()
        self.f.entity.async_update_entity('script.source_probe',
                                        new_entity_id='script.foreign_source')
        for sample in (sampler.sample, binding._runtime_sample):
            with self.assertRaises(binding.SourceBindingError):
                sample(self.f.hass, evidence, observed)

    async def test_compiled_sample_still_observes_actual_script_reload_projection_and_token(self):
        binding, evidence, observed, sampler, before = await self.compiled_sample()
        path = self.f.root / 'scripts/one.yaml'
        path.write_text('source_probe:\n  sequence:\n    - variables: {sample: changed}\n')
        await self.f.hass.services.async_call('script', 'reload', {}, blocking=True)
        await self.f.hass.async_block_till_done()
        after = sampler.sample(self.f.hass, evidence, observed)
        self.assertEqual(after, binding._runtime_sample(self.f.hass, evidence, observed))
        self.assertIn('runtime_source_projection_mismatch', after[1])
        self.assertNotEqual(after[2], before[2])

    async def test_same_original_sampler_can_verify_sealed_script_after_and_reverse(self):
        from homeassistant.core import Context
        from importlib import import_module
        receipt, evidence = await self.prepare()
        binding = import_module(fixture.fixtures.PACKAGE + '.yaml_source_binding')
        discovery = import_module(fixture.fixtures.PACKAGE + '.native_discovery_inputs')
        tx = import_module(fixture.fixtures.PACKAGE + '.transaction')
        observed = await discovery.async_observe_discovery_inputs(self.f.hass, guard=lambda: None)
        sampler = binding._RuntimeSourceSampler.bind(evidence, observed)
        before = (('automation', tx.Position.BEFORE), ('script', tx.Position.BEFORE))
        after = (('automation', tx.Position.BEFORE), ('script', tx.Position.AFTER))
        original = sampler.sample_at_positions(self.f.hass, evidence, observed, receipt, before)
        self.assertFalse(original[1])
        self.assertIn('runtime_source_projection_mismatch',
            sampler.sample_at_positions(self.f.hass, evidence, observed, receipt, after)[1])
        planner = import_module(fixture.fixtures.PACKAGE + '.yaml_plan')
        plan = planner.plan_yaml(self.f.root, {'sensor.original': 'sensor.changed'})
        original_bytes = {p.path: (self.f.root / p.path).read_bytes() for p in plan.patches}
        original_uuid = self.f.entity.async_get('script.source_probe').id
        for patch in plan.patches:
            (self.f.root / patch.path).write_bytes(patch.proposed_bytes)
        # These are owned fixture edits/reloads to qualify the read-only sampler,
        # not a server-owned migration or a fixture-created mutation permission.
        await self.f.hass.services.async_call('script', 'reload', {}, blocking=True, context=Context())
        await self.f.hass.async_block_till_done()
        proposed = sampler.sample_at_positions(self.f.hass, evidence, observed, receipt, after)
        self.assertFalse(proposed[1], proposed[1])
        self.assertEqual(proposed[0], original[0])
        self.assertNotEqual(proposed[2], original[2])
        self.assertEqual(self.f.entity.async_get('script.source_probe').id, original_uuid)
        self.assertIn('runtime_source_projection_mismatch',
                      sampler.sample(self.f.hass, evidence, observed)[1])
        self.assertIn('runtime_source_projection_mismatch',
            sampler.sample_at_positions(self.f.hass, evidence, observed, receipt, before)[1])
        for path, raw in original_bytes.items():
            (self.f.root / path).write_bytes(raw)
        await self.f.hass.services.async_call('script', 'reload', {}, blocking=True, context=Context())
        await self.f.hass.async_block_till_done()
        restored = sampler.sample_at_positions(self.f.hass, evidence, observed, receipt, before)
        self.assertFalse(restored[1], restored[1])
        self.assertEqual(restored[0], original[0])
        self.assertEqual(self.f.entity.async_get('script.source_probe').id, original_uuid)

    async def test_phase_sampler_cannot_adopt_unplanned_script_body_or_registry_id(self):
        from homeassistant.core import Context
        from importlib import import_module
        receipt, evidence = await self.prepare()
        binding = import_module(fixture.fixtures.PACKAGE + '.yaml_source_binding')
        discovery = import_module(fixture.fixtures.PACKAGE + '.native_discovery_inputs')
        tx = import_module(fixture.fixtures.PACKAGE + '.transaction')
        observed = await discovery.async_observe_discovery_inputs(self.f.hass, guard=lambda: None)
        sampler = binding._RuntimeSourceSampler.bind(evidence, observed)
        after = (('automation', tx.Position.BEFORE), ('script', tx.Position.AFTER))
        path = self.f.root / 'scripts/one.yaml'
        path.write_text('source_probe:\n  sequence:\n    - variables: {sample: unplanned}\n')
        await self.f.hass.services.async_call('script', 'reload', {}, blocking=True, context=Context())
        await self.f.hass.async_block_till_done()
        result = sampler.sample_at_positions(self.f.hass, evidence, observed, receipt, after)
        self.assertIn('runtime_source_projection_mismatch', result[1])
        self.f.entity.async_update_entity('script.source_probe', new_entity_id='script.foreign_source')
        with self.assertRaises(binding.SourceBindingError):
            sampler.sample_at_positions(self.f.hass, evidence, observed, receipt, after)

    async def test_compiled_sample_still_observes_actual_entity_component_removal(self):
        from homeassistant.helpers.entity_component import DATA_INSTANCES
        binding, evidence, observed, sampler, before = await self.compiled_sample()
        component = self.f.hass.data[DATA_INSTANCES]['script']
        await component.async_remove_entity('script.source_probe')
        await self.f.hass.async_block_till_done()
        after = sampler.sample(self.f.hass, evidence, observed)
        self.assertEqual(after, binding._runtime_sample(self.f.hass, evidence, observed))
        self.assertIn('runtime_source_registry_identity_unverified', after[1])
        self.assertNotEqual(after, before)
