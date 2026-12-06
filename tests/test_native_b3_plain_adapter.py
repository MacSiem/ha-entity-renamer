"""Private b3 constructor proof; no public server or effect authority."""
import json
import importlib
from dataclasses import replace
from unittest.mock import patch
import unittest
import test_native_template_consumers as fixture


@unittest.skipUnless(fixture.fixture.fixtures.HAS_HA, 'actual pinned HA required')
class B3PlainAdapterTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixture.NativeTemplateConsumerTests.asyncSetUp
    _before_start = fixture.NativeTemplateConsumerTests._before_start
    _flush_documents = fixture.NativeTemplateConsumerTests._flush_documents
    prepare = fixture.NativeTemplateConsumerTests.prepare

    def module(self, name):
        return importlib.import_module(fixture.fixture.fixtures.PACKAGE + '.' + name)

    async def test_native_constructors_and_scope(self):
        from homeassistant.const import __version__
        # 2026.12.0 runs on the 2026.12.0b3 profile (core_profile.ALIASES).
        self.assertIn(__version__, ('2026.12.0b3', '2026.12.0'))
        await self.prepare('yaml', variant='sensor', validate=False)
        mapping = {self.source_id: 'sensor.adapter_next'}
        plan = self.module('yaml_plan').plan_yaml(self.f.root, mapping)
        self.assertTrue(plan.ready, plan.issues)
        result = await self.module('yaml_validation').async_validate_proposed_with_template_state_sources(
            self.f.hass, plan, mapping, self.f.root.parent, with_state_program=True)
        program = result.state_config_program
        self.assertIsNotNone(program)
        native = self.module('native_template_consumers')
        transport = self.module('native_template_binding_transport')
        state = self.module('native_template_state_binding')
        for cls in (native._Native, transport._Runtime, state._StateRuntime):
            with self.assertRaises(ValueError):
                cls(self.f.hass)
            actual = cls(self.f.hass, state_program=program)
            proof = actual if cls is native._Native else actual.native
            self.assertEqual(proof.version, '2026.12.0b3')
            actual.sources()
            actual.bindings()
            before = json.loads(program.original_json)
            before['rows'][0][0] = 'template.binary_sensor'
            with self.assertRaises(ValueError):
                cls(self.f.hass, state_program=replace(program, original_json=json.dumps(before).encode()))
            # Since 5.0.0 a newer beta (b4) resolves to the b3 profile; a Core below
            # MINIMUM has no profile and must still be refused.
            with patch('homeassistant.const.__version__', '2025.5.0'):
                with self.assertRaises(ValueError):
                    cls(self.f.hass, state_program=program)
        before = json.loads(program.original_json)
        before['rows'][0][2][3]['$map'].append(['icon', {'$template': 'mdi:test'}])
        with self.assertRaises(ValueError):
            state._StateRuntime(self.f.hass, state_program=replace(program, original_json=json.dumps(before).encode()))
