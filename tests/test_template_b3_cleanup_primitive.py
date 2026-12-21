"""Exercise the shared b3 cleanup ownership primitive on a native YAML sensor."""
import importlib
from types import SimpleNamespace

import test_native_template_consumers as fixture


class B3CleanupPrimitive(fixture.NativeTemplateConsumerTests):
    async def test_native_replacement_and_entity_owned_cleanup(self):
        # The product reads the Core profile; 2026.12.0 runs on the 2026.12.0b3 profile.
        __version__ = importlib.import_module(fixture.fixture.fixtures.PACKAGE + '.core_profile').__version__
        if __version__ not in ('2026.12.0b3', '2026.12.3'):
            self.skipTest('Core 2026.12 profile only')
        from homeassistant.core import callback
        from homeassistant.helpers.event import TrackTemplateResultInfo
        module = importlib.import_module(fixture.fixture.fixtures.PACKAGE + '.native_template_consumers')
        await self.prepare('yaml', validate=False)
        entity, hass = self.consumer, self.f.hass
        old = entity._template_result_info
        index, cleanup = module._cleanup_index(SimpleNamespace(version=__version__), entity, old)
        callbacks = tuple(entity._on_remove)
        replacement = TrackTemplateResultInfo(hass, old._track_templates, entity._handle_results,
                                              has_super_template=False)
        replacement.async_setup()
        old.async_remove()
        entity._template_result_info = replacement
        self.assertIs(module._cleanup_index(SimpleNamespace(version=__version__), entity, replacement)[1], cleanup)
        self.assertEqual(tuple(entity._on_remove), callbacks)
        self.assertIs(entity._on_remove[index], cleanup)
        observed = []
        @callback
        def changed(event):
            if event.data['entity_id'] == entity.entity_id and event.data['new_state'] is not None:
                observed.append(event.data['new_state'].state)
        remove = hass.bus.async_listen('state_changed', changed)
        try:
            await self.emit(5)
            self.assertEqual(observed, ['10'])
            await entity.async_remove()
            observed.clear()
            self.producer._attr_native_value = 7
            self.producer.async_write_ha_state()
            await hass.async_block_till_done()
            self.assertEqual(observed, [])
        finally:
            remove()
