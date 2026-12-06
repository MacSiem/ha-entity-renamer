"""Actual native consumers; owner runs tests-only RED before product GREEN.

Reuse the forward/activation fixture, native Lovelace managers/Store and actual
Energy singleton. No prepared inputs, State injection or writer interception.
"""
import importlib
import sys
import threading
import unittest

import test_native_template_forward as forward


@unittest.skipUnless(forward.fixtures.HAS_HA, 'actual pinned HA required')
class NativeTemplateForwardConsumerTests(forward.NativeTemplateForwardTests):
    empty_consumers = False

    async def _fixture(self):
        result = await super()._fixture()
        from homeassistant.const import __version__
        from homeassistant.components.lovelace import LovelaceData
        from homeassistant.components.lovelace.const import LOVELACE_DATA
        from homeassistant.components.lovelace.dashboard import LovelaceStorage
        from homeassistant.components.energy.data import async_get_manager
        from homeassistant.setup import async_setup_component
        from homeassistant.config import async_hass_config_yaml
        hass, root = self.f.hass, self.f.root
        # Concrete actual native boundary, as in test_native_discovery_consumers.
        self.dashboard = LovelaceStorage(hass, None)
        kwargs = {'resource_mode' if __version__ in ('2026.10.2', '2026.10.4') else 'mode': 'storage'}
        hass.data[LOVELACE_DATA] = LovelaceData(**kwargs,
            dashboards={None: self.dashboard}, resources=None, yaml_dashboards={})
        self.energy = await async_get_manager(hass)
        if not self.empty_consumers:
            await self.dashboard.async_save({'views': [{'cards': [
                {'type': 'entity', 'entity': 'sensor.unrelated'}]}]})
            prefs = self.energy.default_preferences()
            prefs['energy_sources'] = [{'type': 'solar', 'stat_energy_from': 'sensor.unrelated'}]
            await self.energy.async_update(prefs)
            await self.energy._store.async_save(self.energy.data)
            (root / 'configuration.yaml').write_text(
                'automation:\n- id: consumer_scope_unrelated\n  alias: Unrelated consumer\n'
                '  initial_state: false\n  triggers:\n  - trigger: event\n'
                '    event_type: consumer_scope_unrelated\n  actions:\n'
                '  - variables: {retained: unrelated}\nscript:\n  unrelated:\n    sequence:\n'
                '    - variables:\n        retained: "unrelated"\n')
        else:
            # The untouched actual managers plus durable absence prove empty.
            (root / 'configuration.yaml').write_text('automation: []\nscript: {}\n')
        cfg = await async_hass_config_yaml(hass)
        for domain in ('automation', 'script'):
            self.assertTrue(await async_setup_component(hass, domain, cfg))
        await hass.async_block_till_done()
        module = result[0]
        observed = await module('native_discovery_consumers').async_observe_discovery_consumers(
            hass, guard=lambda: None)
        self.assertEqual((observed.dashboard.status, observed.energy.status), ('COMPLETE', 'COMPLETE'))
        # Qualify the actual settled native runtime before invoking the writer.
        # Keep the original projection error instead of its sanitized wrapper.
        for domain in ('automation', 'script'):
            module('yaml_runtime_observer').NativeYAMLRuntimeReadback(hass)._projection(domain)
        self.original_consumers = observed
        return (*result[:-1], await self._flush_documents())

    async def test_server_forward_then_fresh_strict_reverse_same_original(self):
        await super().test_server_forward_then_fresh_strict_reverse_same_original()
        module = importlib.import_module(
            forward.fixtures.PACKAGE + '.native_discovery_consumers')
        observed = await module.async_observe_discovery_consumers(self.f.hass, guard=lambda: None)
        self.assertEqual(observed, self.original_consumers)

    async def test_empty_native_consumers_forward_and_fresh_reverse(self):
        self.empty_consumers = True
        await self.test_server_forward_then_fresh_strict_reverse_same_original()

    async def _consumer_negative(self, family, *, late=False, marker=None, admitted=False):
        module, entry, mapping, _, original, _ = await self._fixture()
        runtime = await self._runtime(module)
        factory = module('native_template_forward').NativeTemplateForward
        async def refresh():
            return None
        async def change():
            if family == 'dashboard':
                if marker == 'literal':
                    # Custom card with the selected ID in an unclassified field.
                    cards = [{'type': 'custom:unsupported', 'note': 'uses ' + next(iter(mapping))}]
                elif marker == 'opaque':
                    # Custom card without any selected-ID hit (README: custom
                    # references may not be discoverable; no literal hit admits).
                    cards = [{'type': 'custom:unsupported'}]
                else:
                    cards = [{'type': 'entity', 'entity': next(iter(mapping))}]
                config = {'views': [{'cards': cards}]}
                await self.dashboard.async_save(config)
            elif family == 'dashboard_yaml':
                from homeassistant.components.lovelace.const import LOVELACE_DATA
                from homeassistant.components.lovelace.dashboard import LovelaceYAML
                metadata = {'mode': 'yaml', 'filename': 'consumer-board.yaml', 'title': 'Read only YAML'}
                (self.f.root / 'consumer-board.yaml').write_text('views: []\n')
                data = self.f.hass.data[LOVELACE_DATA]
                data.yaml_dashboards['consumer-yaml'] = metadata
                data.dashboards['consumer-yaml'] = LovelaceYAML(self.f.hass, 'consumer-yaml', metadata)
            elif family == 'energy_unknown':
                await self.energy._store.async_save({'unsupported_schema': True})
            elif family == 'dashboard_disk':
                await self.dashboard._store.async_save({'config': {'views': []}})
            elif family == 'energy':
                prefs = self.energy.default_preferences()
                prefs['energy_sources'] = [{'type': 'solar', 'stat_energy_from': next(iter(mapping))}]
                await self.energy.async_update(prefs)
                await self.energy._store.async_save(self.energy.data)
            else:
                (self.f.root / 'configuration.yaml').write_text(
                    'automation: []\nscript:\n  unrelated:\n    sequence:\n'
                    '    - action: homeassistant.turn_on\n      target:\n'
                    '        entity_id: ' + next(iter(mapping)) + '\n')
                await self.f.hass.services.async_call('script', 'reload', blocking=True)
            await self.f.hass.async_block_till_done()
        async with runtime.operation_lock:
            session = None
            try:
                if late:
                    session = await factory.prepare(self.f.hass, mapping, guard=lambda: None, refresh=refresh)
                await change()
                before = await self._flush_documents()
                if admitted:
                    # Review only: preparation is admitted and has no effect.
                    session = await factory.prepare(self.f.hass, mapping, guard=lambda: None, refresh=refresh)
                    self.assertIsNotNone(session)
                    session.close()
                    session = None
                else:
                    with self.assertRaises((ValueError, module('transaction').Refused)):
                        if late:
                            await session.apply()
                        else:
                            await factory.prepare(self.f.hass, mapping, guard=lambda: None, refresh=refresh)
                self._same_native_documents(before, await self._flush_documents())
                self.assertEqual(module('helper_native').read_entry(self.f.hass, entry.entry_id), original)
                self.assertEqual(entry.state.value, 'loaded')
                self.assertEqual(self.producer.entity_id, next(iter(mapping)))
            finally:
                if session is not None:
                    session.close()

    async def test_actual_dashboard_reference_refuses(self):
        await self._consumer_negative('dashboard')

    async def test_actual_energy_reference_refuses(self):
        await self._consumer_negative('energy')

    async def test_actual_script_reference_refuses(self):
        await self._consumer_negative('script')

    async def test_actual_dashboard_custom_card_literal_hit_refuses(self):
        await self._consumer_negative('dashboard', marker='literal')

    async def test_actual_dashboard_custom_card_without_literal_hit_is_admitted(self):
        # Since the generic dashboard qualification (d5541ad, 575ef21) a custom
        # card without a selected-ID hit no longer blocks the review.
        await self._consumer_negative('dashboard', marker='opaque', admitted=True)

    async def test_unproved_native_yaml_dashboard_route_refuses(self):
        await self._consumer_negative('dashboard_yaml')

    async def test_unknown_actual_energy_schema_refuses(self):
        await self._consumer_negative('energy_unknown')

    async def test_late_dashboard_change_refuses_before_unload(self):
        await self._consumer_negative('dashboard', late=True)

    async def test_late_energy_change_refuses_before_unload(self):
        await self._consumer_negative('energy', late=True)

    async def test_late_dashboard_disk_drift_refuses_before_unload(self):
        await self._consumer_negative('dashboard_disk', late=True)

    async def test_late_script_reload_refuses_before_unload(self):
        await self._consumer_negative('script', late=True)

    async def test_source_manager_change_during_consumer_io_refuses_stale_observation(self):
        module, entry, mapping, _, original, _ = await self._fixture()
        runtime = await self._runtime(module)
        factory_module = module('native_template_forward')
        async def refresh():
            return None
        async with runtime.operation_lock:
            session = await factory_module.NativeTemplateForward.prepare(
                self.f.hass, mapping, guard=lambda: None, refresh=refresh)
            changed = threading.Event()
            seen = []
            code = factory_module._UnchangedConsumers.physical.__code__
            def change_native_source():
                self.f.entity.async_update_entity(next(iter(mapping)), name='Foreign native edit')
                seen.append(True)
                changed.set()
            def observe(current_code, offset):
                frame = sys._getframe()
                while frame is not None and frame.f_code is not current_code:
                    frame = frame.f_back
                if (frame is None or frame.f_locals.get('self') is not session._unchanged_consumers
                        or changed.is_set()):
                    return
                self.f.hass.loop.call_soon_threadsafe(change_native_source)
                if not changed.wait(10):
                    raise AssertionError('native loop edit did not complete during actual consumer IO')
            tool = None
            for ident in range(6):
                try:
                    sys.monitoring.use_tool_id(ident, 'actual consumer IO native source drift')
                except ValueError:
                    continue
                tool = ident
                break
            self.assertIsNotNone(tool)
            try:
                sys.monitoring.register_callback(tool, sys.monitoring.events.PY_START, observe)
                sys.monitoring.set_local_events(tool, code, sys.monitoring.events.PY_START)
                with self.assertRaises(ValueError):
                    await session._observe()
                self.assertEqual(seen, [True])
                self.assertEqual(module('helper_native').read_entry(self.f.hass, entry.entry_id), original)
                self.assertEqual(entry.state.value, 'loaded')
                self.assertEqual(self.producer.entity_id, next(iter(mapping)))
            finally:
                sys.monitoring.set_local_events(tool, code, 0)
                sys.monitoring.register_callback(tool, sys.monitoring.events.PY_START, None)
                sys.monitoring.free_tool_id(tool)
                session.close()


    async def test_bound_consumer_guard_refuses_equivalent_source_snapshot_replacements(self):
        from dataclasses import replace
        module, _, mapping, _, _, _ = await self._fixture()
        runtime = await self._runtime(module)
        async def refresh():
            return None
        async with runtime.operation_lock:
            session = await module('native_template_forward').NativeTemplateForward.prepare(
                self.f.hass, mapping, guard=lambda: None, refresh=refresh)
            consumers = session._unchanged_consumers
            try:
                consumers.check()
                saved = (consumers.evidence, consumers.observed, consumers.runtime_sampler)
                for name, replacement in (
                        ('evidence', replace(consumers.evidence)),
                        ('observed', replace(consumers.observed)),
                        ('runtime_sampler', {'rows': consumers.runtime_sampler._rows})):
                    old = getattr(consumers, name)
                    setattr(consumers, name, replacement)
                    try:
                        with self.assertRaises((ValueError, module('transaction').Refused)):
                            consumers.check()
                    finally:
                        setattr(consumers, name, old)
                    consumers.check()
                self.assertEqual((consumers.evidence, consumers.observed,
                                  consumers.runtime_sampler), saved)
            finally:
                session.close()
