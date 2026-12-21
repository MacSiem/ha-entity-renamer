"""Read-only evidence for native b3; does not qualify product cutover."""
import importlib
from pathlib import Path
from unittest.mock import patch

import test_native_template_consumers as fixture


class B3NativeObservation(fixture.NativeTemplateConsumerTests):
    async def test_native_cleanup_renderer_and_actual_source_events(self):
        # The product reads the Core profile; 2026.12.0 runs on the 2026.12.0b3 profile.
        __version__ = importlib.import_module(fixture.fixture.fixtures.PACKAGE + '.core_profile').__version__
        if __version__ not in ('2026.12.0b3', '2026.12.3'):
            self.skipTest('exact b3 native observation')
        from homeassistant import __file__ as ha_file
        from homeassistant.components.template.template_entity import TemplateEntity
        from homeassistant.core import callback
        from homeassistant.helpers.event import TrackTemplateResultInfo
        proof = importlib.import_module(fixture.fixture.fixtures.PACKAGE + '.native_unload_code_proof')
        root = Path(ha_file).resolve().parent
        pins = {'components/template/template_entity.py':
                '4897195f323a8682386149a7d4f66a344c27b188a7c854ba1564ad9172fc6ff8'}
        refs = [(TemplateEntity, name) for name in ('_handle_results', '_async_write_render_state',
                '_add_render_state', '_async_remove_template_result_info', '_async_template_startup')]
        methods, codes = proof.prove_methods(root, pins, refs)
        await self.prepare('yaml', validate=False)
        entity, hass = self.consumer, self.f.hass
        tracker = entity._template_result_info
        cleanup = [cb for cb in entity._on_remove if getattr(cb, '__self__', None) is entity
                   and getattr(cb, '__func__', None) is TemplateEntity._async_remove_template_result_info]
        self.assertEqual(len(cleanup), 1)
        self.assertFalse(any(getattr(cb, '__self__', None) is tracker
            and getattr(cb, '__func__', None) is TrackTemplateResultInfo.async_remove
            for cb in entity._on_remove))
        self.assertIs(entity._writing_render_state, False)
        history = entity._render_states
        self.assertIs(type(history), list)
        observed = []
        @callback
        def changed(event):
            if event.data['entity_id'] == entity.entity_id:
                observed.append(event.data['new_state'])
        remove = hass.bus.async_listen('state_changed', changed)
        try:
            await self.emit(5)
            await self.emit(7)
        finally:
            remove()
        self.assertEqual([state.state for state in observed], ['10', '14'])
        self.assertIs(entity._writing_render_state, False)
        self.assertIs(entity._render_states, history)
        self.assertTrue(any(state is observed[-1] for state in history))
        self.assertIs(entity._template_result_info, tracker)
        self.assertEqual(sum(getattr(cb, '__self__', None) is entity and
            getattr(cb, '__func__', None) is TemplateEntity._async_remove_template_result_info
            for cb in entity._on_remove), 1)
        proof.unchanged(refs, methods, codes)
        native = importlib.import_module(fixture.fixture.fixtures.PACKAGE + '.native_template_consumers')
        with self.assertRaisesRegex(native.TemplateConsumerError, 'native_runtime_unverified'):
            native._Native(hass)
        # Since 5.0.0 a newer beta (b4) resolves to the b3 profile; a Core below
        # MINIMUM has no profile and must still be refused.
        with patch('homeassistant.const.__version__', '2025.5.0'):
            with self.assertRaisesRegex(native.TemplateConsumerError, 'native_runtime_unverified'):
                native._Native(hass)
