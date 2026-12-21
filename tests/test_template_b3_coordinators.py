"""Read the real Core 2026.12 coordinator inventory and build the native proof."""
from core_versions import CORE_12
import hashlib
import importlib
from pathlib import Path
import unittest

import test_native_helper_quiescence as fixture


@unittest.skipUnless(fixture.fixtures.HAS_HA, 'requires actual Home Assistant')
class NativeCoordinatorInventory(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixture.NativeHelperQuiescenceTests.asyncSetUp
    _before_start = fixture.NativeHelperQuiescenceTests._before_start
    _flush_documents = fixture.NativeHelperQuiescenceTests._flush_documents

    async def test_native_b3_coordinator_inventory(self):
        from homeassistant.const import __version__
        if __version__ not in CORE_12:
            self.skipTest('Core 2026.12 only')
        from homeassistant.components.template import helpers
        from homeassistant.config import async_hass_config_yaml
        from homeassistant.setup import async_setup_component
        self.assertEqual(hashlib.sha256(Path(helpers.__file__).read_bytes()).hexdigest(),
            '1da6e0b6eb88e8f9ac6f37975aa93345a6429ccba3ae4976014b7e5b6ec011fc')
        (self.f.root / 'configuration.yaml').write_text('''template:
- triggers:
  - trigger: state
    entity_id: sensor.original
  sensor:
  - name: Triggered observation
    state: "{{ states('sensor.original') }}"
''')
        config = await async_hass_config_yaml(self.f.hass)
        self.assertTrue(await async_setup_component(self.f.hass, 'template', config))
        await self.f.hass.async_block_till_done()
        coordinators = self.f.hass.data[helpers.DATA_COORDINATORS]
        self.assertIs(type(coordinators), list)
        self.assertEqual(len(coordinators), 1)
        native = importlib.import_module(fixture.fixtures.PACKAGE + '.native_template_consumers')
        self.assertIs(native.native_coordinators(self.f.hass), coordinators)
        # Since 5.0.0 Core 2026.12 has the full native proof (as 2026.11.1).
        proof = native._Native(self.f.hass)
        self.assertIn(proof.version, ('2026.12.0b3', '2026.12.3'))
        self.assertIs(native.native_coordinators(proof.hass), coordinators)
