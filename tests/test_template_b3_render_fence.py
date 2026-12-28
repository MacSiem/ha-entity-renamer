"""Native b3 render history fencing, without authorizing runtime cutover."""
import importlib
from types import SimpleNamespace

import test_native_template_consumers as fixture


class B3RenderFence(fixture.NativeTemplateConsumerTests):
    async def test_native_history_and_active_write_fence(self):
        # The product reads the Core profile; 2026.12.0 runs on the 2026.12.0b3 profile.
        __version__ = importlib.import_module(fixture.fixture.fixtures.PACKAGE + '.core_profile').__version__
        if __version__ not in ('2026.12.0b3', '2026.12.3'):
            self.skipTest('Core 2026.12 profile only')
        module = importlib.import_module(fixture.fixture.fixtures.PACKAGE + '.native_template_binding_transport')
        consumers = importlib.import_module(fixture.fixture.fixtures.PACKAGE + '.native_template_consumers')
        await self.prepare('yaml', validate=False)
        entity = self.consumer
        native = SimpleNamespace(version=__version__)
        fence = module._capture_render_fence(native, entity)
        module._check_render_fence(entity, fence)
        await self.emit(5)
        with self.assertRaisesRegex(consumers.TemplateConsumerError, 'template_binding_render_history_changed'):
            module._check_render_fence(entity, fence)
        fence = module._capture_render_fence(native, entity)
        module._check_render_fence(entity, fence)
        entity._writing_render_state = True
        try:
            with self.assertRaisesRegex(consumers.TemplateConsumerError, 'template_binding_render_write_active'):
                module._capture_render_fence(native, entity)
            with self.assertRaisesRegex(consumers.TemplateConsumerError, 'template_binding_render_history_changed'):
                module._check_render_fence(entity, fence)
        finally:
            entity._writing_render_state = False
        module._check_render_fence(entity, fence)
        await self.emit(7)
        self.assertIsNone(module._capture_render_fence(SimpleNamespace(version='2026.11.1'), entity))
