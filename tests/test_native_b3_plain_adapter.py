"""Private b3 constructor proof; no public server or effect authority."""
import json
from dataclasses import replace
from unittest.mock import patch
import unittest
import test_native_template_yaml_server as server


@unittest.skipUnless(server.activation.fixture.fixtures.HAS_HA, 'actual pinned HA required')
class B3PlainAdapterTests(unittest.IsolatedAsyncioTestCase):
    with_yaml = True
    asyncSetUp = server.NativeTemplateYAMLServerTests.asyncSetUp
    _before_start = server.NativeTemplateYAMLServerTests._before_start
    _flush_documents = server.NativeTemplateYAMLServerTests._flush_documents
    prepare = server.NativeTemplateYAMLServerTests.prepare
    module = server.NativeTemplateYAMLServerTests.module

    async def test_native_constructors_and_scope(self):
        from homeassistant.const import __version__
        self.assertEqual(__version__, '2026.12.0b3')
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
            with patch('homeassistant.const.__version__', '2026.12.0b4'):
                with self.assertRaises(ValueError):
                    cls(self.f.hass, state_program=program)
        before = json.loads(program.original_json)
        before['rows'][0][2][3]['$map'].append(['icon', {'$template': 'mdi:test'}])
        with self.assertRaises(ValueError):
            state._StateRuntime(self.f.hass, state_program=replace(program, original_json=json.dumps(before).encode()))
