"""Real native schema prefix compilation; no live setup/reload/actions or apply."""
from core_versions import CORE_12
import importlib
import json
import os
import unittest
from unittest.mock import patch

import test_native_helper_quiescence as fixture


@unittest.skipUnless(fixture.fixtures.HAS_HA, 'actual pinned HA required')
class NativeDependentConfigProgramTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixture.NativeHelperQuiescenceTests.asyncSetUp
    _before_start = fixture.NativeHelperQuiescenceTests._before_start
    _flush_documents = fixture.NativeHelperQuiescenceTests._flush_documents

    def module(self, name):
        return importlib.import_module(fixture.fixtures.PACKAGE + '.' + name)

    async def compile(self, *, empty_automation=False, secret=False, mixed=False, environment=False,
                      integer_keys=False):
        root = self.f.root
        (root / 'configuration.yaml').write_text('script: !include scripts.yaml\n' +
            ('automation: []\n' if empty_automation else 'automation: !include automations.yaml\n'))
        # Literal producer, alias, nested action and ordinary metadata:
        # only source-planner-accounted references may change.
        (root / 'scripts.yaml').write_text('''probe:
  alias: Unchanged script metadata
  sequence:
    - variables:
        source: sensor.original
        alias: "{{ source }}"
    - if: "{{ is_state(alias, 'on') }}"
      then:
        - variables:
            value: "{{ states('sensor.second') }}"
      else:
        - variables:
            value: "{{ states(alias) }}"
''')
        (root / 'automations.yaml').write_text('''- id: dependent_probe
  alias: Unchanged automation metadata
  triggers:
    - trigger: state
      entity_id: sensor.original
  actions:
    - variables:
        sample: "{{ states('sensor.original') ~ states('sensor.second') }}"
''' + ('        lookup: {1: first, one: second}\n' if integer_keys else ''))
        if mixed:
            with (root / 'configuration.yaml').open('a') as stream:
                stream.write('template: !include templates.yaml\n')
            (root / 'templates.yaml').write_text('''- sensor:
    - name: Dependent program template
      unique_id: dependent_template
      state: "{{ states('sensor.original') ~ states('sensor.second') }}"
''')
        if secret:
            with (root / 'scripts.yaml').open('a') as stream:
                stream.write('  description: !secret synthetic_description\n')
            (root / 'secrets.yaml').write_text('synthetic_description: local_synthetic_fixture\n')
        if environment:
            with (root / 'scripts.yaml').open('a') as stream:
                stream.write('  description: !env_var RENAMER_SYNTHETIC_DESCRIPTOR_ENV\n')
        mapping = {'sensor.original': 'sensor.changed', 'sensor.second': 'sensor.other'}
        plan = self.module('yaml_plan').plan_yaml(root, mapping)
        if environment:
            # The existing planner already rejects this external resolver.
            # The descriptor policy separately refuses before normalization.
            self.assertFalse(plan.ready)
            self.assertIn('unsupported_yaml_tag', {issue.code for issue in plan.issues})
            with self.assertRaisesRegex(ValueError, 'secret_scope_unverified'):
                self.module('dependent_config_program').assert_reference_only(
                    root, tuple(row.path for row in plan.files))
        else:
            self.assertTrue(plan.ready, plan.issues)
        validate = self.module('yaml_validation')
        if mixed:
            result = await validate.async_validate_proposed_with_template_state_sources(
                self.f.hass, plan, mapping, root.parent, with_state_program=True, with_dependent_program=True)
        else:
            result = await validate.async_validate_proposed_with_dependent_config_program(
                self.f.hass, plan, mapping, root.parent)
        return result, plan, mapping

    async def test_full_native_prefixes_same_original_codec_and_tamper_guards(self):
        result, plan, mapping = await self.compile()
        p = result.config_program
        module = self.module('dependent_config_program')
        masks = [frozenset(), frozenset({'sensor.original'}), frozenset(mapping)]
        images = [p.rows(mask) for mask in masks]
        self.assertEqual(len({module._digest(rows) for rows in images}), 3)
        self.assertTrue(all([domain for domain, _ in rows] == ['automation', 'script'] for rows in images))
        # Fresh inverse reads ORIGINAL image, never reverses replacement strings.
        for before, after, source in [(masks[0], masks[1], 'sensor.original'),
                (masks[1], masks[2], 'sensor.second'), (masks[2], masks[1], 'sensor.second'),
                (masks[1], masks[0], 'sensor.original')]:
            p.assert_edge(before, after, source)
        self.assertEqual(p.rows(frozenset()), images[0])
        self.assertIn('Unchanged script metadata', json.dumps(images[-1]))
        for invalid in (frozenset({'sensor.second'}), frozenset({'sensor.foreign'})):
            with self.assertRaises(ValueError):
                p.rows(invalid)
        with self.assertRaises(ValueError):
            p.assert_edge(masks[0], masks[2], 'sensor.original')
        p.assert_sources(result.receipt, result.evidence, plan=plan, mapping=mapping,
                         source_order=tuple(sorted(mapping)))
        payload = module.encode_dependent_config_program(p)
        kwargs = dict(expected_sha256=p.sha256, receipt=result.receipt, evidence=result.evidence,
                      plan=plan, mapping=mapping, source_order=tuple(sorted(mapping)))
        self.assertEqual(module.decode_dependent_config_program(payload, **kwargs), p)
        for index in (1, 2):
            altered = json.loads(payload)
            altered['descriptor']['images'][index]['domains'][0][1][0][0] = 'foreign_key'
            with self.assertRaises(ValueError):
                module.decode_dependent_config_program(module._bytes(altered), **kwargs)
        altered = json.loads(payload)
        altered['descriptor']['images'][1]['files'][0][1] = '0' * 64
        with self.assertRaises(ValueError):
            module.decode_dependent_config_program(module._bytes(altered), **kwargs)
        with self.assertRaises(ValueError):
            module.decode_dependent_config_program(payload, **(kwargs | {'source_order': tuple(reversed(p.source_order))}))
        # Legacy source checker keeps the exact receipt and source evidence.
        receipt, evidence = await self.module('yaml_validation').async_validate_proposed_with_sources(
            self.f.hass, plan, self.f.root.parent)
        self.assertEqual(receipt, result.receipt)
        self.assertEqual(evidence, result.evidence)
        self.assertFalse(p.migration_ready)
        # No native components were set up; no services or state outputs created.
        self.assertFalse(self.f.hass.states.async_entity_ids('automation'))
        self.assertFalse(self.f.hass.states.async_entity_ids('script'))

    async def test_integer_userdata_survives_native_prefix_and_codec(self):
        from homeassistant.const import __version__
        if __version__ in ('2026.11.1', '2026.11.3') + CORE_12:
            self.skipTest('11.1 dependent-only checker is intentionally not admitted')
        result, plan, mapping = await self.compile(integer_keys=True)
        program = result.config_program
        module = self.module('dependent_config_program')
        before = program.rows(frozenset())
        after = program.rows(frozenset(mapping))
        for rows in (before, after):
            encoded = json.dumps(rows)
            self.assertIn('"$int": 1', encoded)
            self.assertIn('"one", "second"', encoded)
        program.assert_sources(result.receipt, result.evidence, plan=plan, mapping=mapping,
                               source_order=tuple(sorted(mapping)))
        payload = module.encode_dependent_config_program(program)
        kwargs = dict(expected_sha256=program.sha256, receipt=result.receipt,
                      evidence=result.evidence, plan=plan, mapping=mapping,
                      source_order=tuple(sorted(mapping)))
        self.assertEqual(module.decode_dependent_config_program(payload, **kwargs), program)
        altered = json.loads(payload)
        encoded = json.dumps(altered).replace('"$int": 1', '"$int": 2', 1)
        with self.assertRaises(ValueError):
            module.decode_dependent_config_program(encoded.encode(), **kwargs)

    async def test_native_integer_variables_and_condition_prefix_images(self):
        import shutil
        import tempfile
        from pathlib import Path
        root = self.f.root
        (root / 'configuration.yaml').write_text('automation: !include automations.yaml\nscript: {}\n')
        (root / 'automations.yaml').write_text('''- id: integer_probe
  triggers:
    - trigger: state
      entity_id: sensor.original
  conditions:
    - condition: state
      entity_id: sensor.second
      state: "on"
  actions:
    - variables:
        lookup: {1: first, one: second}
        sample: "{{ states('sensor.original') }}"
- alias: idless one
  initial_state: false
  triggers: []
  actions: []
- alias: idless two
  initial_state: false
  triggers: []
  actions: []
- alias: idless three
  initial_state: false
  triggers: []
  actions: []
''')
        mapping = {'sensor.original': 'sensor.changed', 'sensor.second': 'sensor.other'}
        planner, worker = self.module('yaml_plan'), self.module('yaml_validation_worker')
        plan = planner.plan_yaml(root, mapping)
        self.assertTrue(plan.ready, plan.issues)
        with tempfile.TemporaryDirectory(dir=root.parent) as temporary:
            after = Path(temporary) / 'after'
            shutil.copytree(root, after)
            for patch in plan.patches:
                (after / patch.path).write_bytes(patch.proposed_bytes)
            proof = worker._template_reference_proof(str(root), str(after), mapping)
            before, candidate, idless_sources = {}, {}, []
            await worker._expected_runtime(str(root), ('automation', 'script'), dependent_descriptors=before,
                                           idless_sources=idless_sources)
            await worker._expected_runtime(str(after), ('automation', 'script'), dependent_descriptors=candidate)
            self.assertIsNotNone(before['automation'])
            self.assertIsNotNone(candidate['automation'])
            self.assertIn('"$int": 1', json.dumps(before))
            idless = [row for row in before['automation'] if row[0].startswith('\0automation:')]
            self.assertEqual(len(idless), 3)
            self.assertEqual(idless, [row for row in candidate['automation'] if row[0].startswith('\0automation:')])
            originals = {row.path: (root / row.path).read_bytes() for row in plan.files}
            ledger = self.module('yaml_source_ledger').extract_source_ledger(plan, originals)
            self.assertFalse(ledger.findings)
            ledger = self.module('yaml_source_ledger').bind_idless_sources(ledger, idless_sources)
            ledger.match_native_keys('automation', tuple(row[0] for row in before['automation']))
            program = await self.module('dependent_config_program').native_prefix_images(
                str(root), mapping, proof, before, candidate, worker._expected_runtime)
            self.assertEqual(len(program['images']), 3)
            self.assertEqual(json.loads(json.dumps(program)), program)
            digest = self.module('dependent_config_program')._digest
            self.assertNotEqual(digest(program['images'][0]), digest(program['images'][-1]))
            altered = json.loads(json.dumps(program).replace('"$int": 1', '"$int": 2', 1))
            self.assertNotEqual(digest(program), digest(altered))
            pairs = self.module('dependent_config_program')._pair_program_rows
            first, last = dict(program['images'][0]['domains']), dict(program['images'][-1]['domains'])
            pairs(first, last, 'sensor.original', mapping, reverse=False)
            import copy
            changed = copy.deepcopy(last)
            next(row for row in changed['automation'] if row[0].startswith('\0automation:'))[-1] = 'foreign'
            with self.assertRaises(ValueError):
                pairs(first, changed, 'sensor.original', mapping, reverse=False)

    async def test_unchanged_empty_family_is_present_in_every_native_image(self):
        result, _, mapping = await self.compile(empty_automation=True)
        for active in (frozenset(), frozenset({'sensor.original'}), frozenset(mapping)):
            self.assertEqual(dict(result.config_program.rows(active))['automation'], [])

    async def test_secret_scope_refuses_without_returning_expanded_descriptors(self):
        with self.assertRaises(self.module('yaml_validation').YAMLValidationError) as raised:
            await self.compile(secret=True)
        self.assertNotIn('local_synthetic_fixture', str(raised.exception))
        self.assertNotIn('local_synthetic_fixture', str(getattr(raised.exception, '__notes__', ())))

    async def test_mixed_template_and_dependents_share_one_original_invocation(self):
        result, plan, mapping = await self.compile(mixed=True)
        p = result.dependent_config_program
        self.assertIsNotNone(result.state_config_program)
        p.assert_sources(result.receipt, result.evidence, plan=plan, mapping=mapping,
                         source_order=tuple(sorted(mapping)))
        self.assertEqual(p.mapping, result.state_config_program.mapping)
        self.assertEqual(result.state_config_program.original_sha256, result.original_sources.sha256)
        self.assertEqual(result.state_config_program.candidate_sha256, result.candidate_sources.sha256)
        legacy = await self.module('yaml_validation').async_validate_proposed_with_template_state_sources(
            self.f.hass, plan, mapping, self.f.root.parent, with_state_program=True)
        self.assertEqual(legacy.receipt, result.receipt)
        self.assertEqual(legacy.evidence, result.evidence)
        self.assertEqual(legacy.state_config_program, result.state_config_program)
        self.assertIsNone(legacy.dependent_config_program)

    async def test_environment_scope_refuses_without_returning_expanded_descriptors(self):
        with patch.dict(os.environ, {'RENAMER_SYNTHETIC_DESCRIPTOR_ENV': 'synthetic_environment_fixture'}):
            with self.assertRaises(self.module('yaml_validation').YAMLValidationError) as raised:
                await self.compile(environment=True)
        self.assertNotIn('synthetic_environment_fixture', str(raised.exception))
        self.assertNotIn('synthetic_environment_fixture', str(getattr(raised.exception, '__notes__', ())))
