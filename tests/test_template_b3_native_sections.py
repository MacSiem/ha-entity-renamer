"""Native source projection gate; no runtime or Apply qualification."""
import unittest
from unittest.mock import AsyncMock, patch

import test_native_template_state_source_profile as profile

# 2026.12.0 runs on the 2026.12.0b3 profile (core_profile.ALIASES).
B3_PROFILE = ('2026.12.0b3', '2026.12.0', '2026.12.1', '2026.12.2', '2026.12.3')


@unittest.skipUnless(profile.fixture.fixtures.HAS_HA, 'requires actual Home Assistant')
class NativeTemplateSectionsTests(profile.NativeTemplateStateSourceProfileTests):
    async def test_native_loader_preserves_complete_sections(self):
        from homeassistant.const import __version__
        if __version__ not in ('2026.11.1',) + B3_PROFILE:
            self.skipTest('outside targeted native profiles')
        checked = await self.checked('''- sensor:
  - unique_id: total
    name: Total
    state: "{{ states('sensor.original') | float(0) }}"
''')
        worker = self.module('yaml_validation_worker')
        rows = worker._template_source_projection(checked, str(self.f.root), full_state=True)
        self.assertIn('template.sensor', {row[0] for row in rows})

    async def test_b3_rejects_partially_invalid_native_sections(self):
        from homeassistant.const import __version__
        from homeassistant.config import async_hass_config_yaml, async_process_component_and_handle_errors
        from homeassistant.loader import async_get_integration
        if __version__ not in B3_PROFILE:
            self.skipTest('b3 native partial validation')
        (self.f.root / 'configuration.yaml').write_text('template: !include template.yaml\n')
        (self.f.root / 'template.yaml').write_text('''- sensor:
  - unique_id: total
    name: Total
    state: "{{ states('sensor.original') | float(0) }}"
- sensor:
  - unique_id: invalid
    state: [invalid]
''')
        config = await async_hass_config_yaml(self.f.hass)
        checked = await async_process_component_and_handle_errors(self.f.hass, config,
            await async_get_integration(self.f.hass, 'template'))
        from homeassistant.components.template.const import TemplateConfigSections
        self.assertIs(type(checked['template']), TemplateConfigSections)
        self.assertTrue(checked['template'].has_invalid_sections)
        self.assertEqual(len(checked['template']), 1)
        with self.assertRaisesRegex(ValueError, 'template_native_sections_incomplete'):
            self.module('yaml_validation_worker')._template_source_projection(checked, str(self.f.root), full_state=True)

    async def test_b3_gate_and_unknown_version_denial(self):
        worker = self.module('yaml_validation_worker')
        options = dict(with_sources=True, template_state_program=True,
            template_source_profile=worker.TEMPLATE_STATE_SOURCE_PROFILE,
            template_reference_mapping={'sensor.original': 'sensor.renamed'})
        from types import SimpleNamespace
        async_check = AsyncMock(return_value=SimpleNamespace(errors=['invalid'], warnings=[]))
        with patch('homeassistant.const.__version__', '2026.12.0b3'), \
             patch.object(worker, '_template_reference_proof', return_value={}), \
             patch('homeassistant.scripts.check_config.async_check_config', async_check):
            self.assertEqual((await worker.check('before', 'after', **options))['status'], 'invalid')
            self.assertEqual((await worker.check('before', 'after'))['status'], 'unsupported_runtime')
            self.assertEqual((await worker.check('before', 'after', **dict(options, native_helpers=(1,))))['status'], 'unsupported_runtime')
            self.assertEqual((await worker.check('before', 'after', **dict(options, registry_only_template=True)))['status'], 'unsupported_runtime')
            self.assertEqual(async_check.await_count, 1)
        # Since 5.0.0 a newer beta (b4) resolves to the b3 profile; a Core below
        # MINIMUM has no profile and must still be refused.
        with patch('homeassistant.const.__version__', '2025.5.0'):
            self.assertEqual((await worker.check('before', 'after', **options))['status'], 'unsupported_runtime')
