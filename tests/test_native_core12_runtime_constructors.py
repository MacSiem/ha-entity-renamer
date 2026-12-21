"""Core 2026.12 native template runtime constructors use the full source pins.

Until 5.0.0 the 2026.12.0b3 profile had only a private plain adapter (one
template sensor state program). Core 2026.12.0 and 2026.12.3 are now qualified
like 2026.11.1: the same constructors prove every pinned method with or
without a state program. No public server or effect authority here.
"""
import importlib
from unittest.mock import patch
import unittest
import test_native_template_consumers as fixture
from core_versions import CORE_12


@unittest.skipUnless(fixture.fixture.fixtures.HAS_HA, 'actual pinned HA required')
class Core12RuntimeConstructorTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixture.NativeTemplateConsumerTests.asyncSetUp
    _before_start = fixture.NativeTemplateConsumerTests._before_start
    _flush_documents = fixture.NativeTemplateConsumerTests._flush_documents
    prepare = fixture.NativeTemplateConsumerTests.prepare

    def module(self, name):
        return importlib.import_module(fixture.fixture.fixtures.PACKAGE + '.' + name)

    async def test_native_constructors_and_scope(self):
        from homeassistant.const import __version__
        if __version__ not in CORE_12:
            self.skipTest('Core 2026.12 constructors')
        profile = self.module('core_profile').__version__
        self.assertIn(profile, ('2026.12.0b3', '2026.12.3'))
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
            for actual in (cls(self.f.hass), cls(self.f.hass, state_program=program)):
                proof = actual if cls is native._Native else actual.native
                self.assertEqual(proof.version, profile)
                # The full Core pin set, never the former private subset.
                sources = self.module('native_utility_setup_audit')._SOURCES
                self.assertEqual((set(sources[profile]) | set(native._PINS[profile])
                                  | set(native._BINARY_PINS[profile])) - set(proof.pins), set())
                actual.sources()
                actual.bindings()
            # Since 5.0.0 a newer beta (b4) resolves to the b3 profile; a Core below
            # MINIMUM has no profile and must still be refused.
            with patch('homeassistant.const.__version__', '2025.5.0'):
                with self.assertRaises(ValueError):
                    cls(self.f.hass, state_program=program)
