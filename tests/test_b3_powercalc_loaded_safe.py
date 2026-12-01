"""One isolated b3/official Powercalc probe; no patched product or vendor."""
import json
import shutil
from datetime import timedelta
import logging
from pathlib import Path
import unittest
import test_native_b3_ordinary_route as ordinary

class B3PowercalcLoaded(ordinary.B3OrdinaryRoute):
    async def _before_loader(self, hass, root):
        import custom_components
        components = root / 'custom_components'
        components.mkdir()
        shutil.copytree('/vendor', components / 'powercalc')
        original = custom_components.__path__
        custom_components.__path__ = [*original, str(components)]
        self.addCleanup(setattr, custom_components, '__path__', original)

    async def test_b3_pc_real_discovery_lifecycle_and_ws(self):
        from homeassistant.setup import async_setup_component
        from homeassistant.helpers.entity_component import EntityComponent
        from homeassistant.helpers.entity_platform import async_get_platforms
        from test_powercalc_profile_inputs import ProfileLight
        runtime, mapping, uuids, original = await self.data(variant='sensor')
        hass, root = self.f.hass, self.f.root
        self.assertTrue(await async_setup_component(hass, 'network', {}))
        light = ProfileLight('B3 Powercalc input')
        component = EntityComponent(logging.getLogger(__name__), 'light', hass, timedelta(seconds=60))
        await component.async_add_entities([light])
        row = {'entity_id': light.entity_id, 'name': 'B3 Powercalc meter', 'unique_id': 'b3-pc-meter',
               'mode': 'fixed', 'fixed': {'power': 10}, 'standby_power': 0,
               'create_energy_sensor': False, 'create_utility_meters': False}
        settings = {'discovery': {'enabled': False}, 'disable_library_download': True,
                    'enable_analytics': False, 'sensors': [row]}
        with (root / 'configuration.yaml').open('a') as f:
            f.write('\npowercalc: ' + json.dumps(settings) + '\n')
        self.assertTrue(await async_setup_component(hass, 'powercalc', {'powercalc': settings}))
        await hass.async_block_till_done()
        entities = [e for p in async_get_platforms(hass, 'powercalc') for e in p.entities.values()]
        meter = next(e for e in entities if e.unique_id == 'b3-pc-meter')
        self.assertIn('powercalc', hass.config.components)
        self.assertEqual(json.loads((root / 'custom_components/powercalc/manifest.json').read_text())['version'], 'v1.27.1')
        await light.async_turn_off()
        await hass.async_block_till_done()
        self.assertEqual(float(hass.states.get(meter.entity_id).state), 0)
        await light.async_turn_on()
        await hass.async_block_till_done()
        self.assertEqual(float(hass.states.get(meter.entity_id).state), 10)
        # Add a real, loaded Core config entry through its native manager.
        from homeassistant.config_entries import ConfigEntry, ConfigEntryState
        from types import MappingProxyType, SimpleNamespace
        from copy import deepcopy
        entry = ConfigEntry(domain='threshold', title='Independent threshold', data={},
            options={'name': 'Independent threshold', 'entity_id': meter.entity_id,
                     'hysteresis': 0.0, 'lower': None, 'upper': 42.5},
            discovery_keys=MappingProxyType({}), source='user', version=1,
            minor_version=2, subentries_data=[], unique_id='b3-real-threshold',
            pref_disable_polling=True)
        await hass.config_entries.async_add(entry)
        await hass.async_block_till_done()
        self.assertIs(entry.state, ConfigEntryState.LOADED)
        await self._flush_documents(initialize=True)
        print('PC_REAL loaded=1 source=%s meter=%s off=0 on=10' % (light.entity_id, meter.entity_id), flush=True)
        async def refresh():
            self.assertTrue(runtime.operation_lock.locked())
        # Separate actual native capture from the strict activation binder.
        from dataclasses import replace
        native = await self.module('native_discovery_inputs').async_observe_discovery_inputs(
            hass, guard=lambda: None, settle=True)
        plans = self.module('helper_native').inventory(hass, mapping)
        binding = self.module('native_configentry_binding')
        with self.assertRaises(binding.SourceBindingError):
            binding.bind_source_consumer(native, plans)
        bound = binding.bind_discovery_source_consumer(native, plans)
        self.assertGreaterEqual(bound.entries, 1)
        altered = deepcopy(plans[0].before)
        altered['options']['b3_drift_probe'] = True
        with self.assertRaises(binding.SourceBindingError):
            binding.bind_discovery_source_consumer(native, (SimpleNamespace(before=altered), *plans[1:]))
        self.assertFalse(bound.can_write)
        self.assertFalse(bound.can_promote)
        with self.assertRaises(binding.SourceBindingError):
            binding.bind_discovery_source_consumer(replace(native, files=native.files[:-1]), plans)
        print('NATIVE_CAPTURE_OK STRICT_ACTIVATION_REJECT READ_BIND_OK DRIFT_REJECT entries=%s' % bound.entries, flush=True)
        review = await runtime.native_yaml_prepare(hass, mapping, actor_id='b3-pc', guard=lambda: None, refresh=refresh)
        print('PREPARE unrelated SUCCESS', review, flush=True)
        coverage = {item['source']: item for item in review['dependencies']['coverage']}
        for name in ('entity_registry', 'device_registry', 'config_entries', 'template'):
            if name in coverage:
                self.assertNotEqual(coverage[name]['reason'], 'native_input_unavailable', coverage)
        self.assertFalse(review['migration_ready'])
        self.assertEqual(coverage['external']['status'], 'UNKNOWN')
        print('COVERAGE_NATIVE', {name: (coverage[name]['status'], coverage[name]['reason']) if name in coverage else 'no limitation reported' for name in ('entity_registry', 'device_registry', 'config_entries', 'template', 'powercalc', 'external')}, flush=True)
        operation, fingerprint = review['operation_id'], review['fingerprint']
        plan = runtime.reviews[operation].plan
        baseline, composition = runtime.preparations.resolve_composition(plan.native_inputs)
        await self.stimulus(5)
        history = self.module('history_guard').NativeHistoryGuard(self.module('recorder_guard').NativeRecorderGuard(hass))
        self.assertTrue(await history.verify(composition.source_history))
        self.assertTrue(await history.verify(composition.consumer_history))
        result = await runtime.native_yaml_apply(hass, operation, fingerprint, actor_id='b3-pc', guard=lambda: None, refresh=refresh)
        self.assertEqual(result['state'], 'applied', result)
        await self.stimulus(7)
        inspected = await runtime.recovery_inspect(hass, operation, fingerprint, guard=lambda: None, refresh=refresh)
        self.assertTrue(inspected['eligible'], inspected)
        restored = await runtime.recovery_restore(hass, operation, fingerprint, guard=lambda: None, refresh=refresh)
        self.assertEqual(restored['state'], 'rolled_back', restored)
        await self.stimulus(11)
        self.assertTrue(await history.verify(composition.source_history))
        self.assertTrue(await history.verify(composition.consumer_history))
        await light.async_turn_off()
        await hass.async_block_till_done()
        self.assertEqual(float(hass.states.get(meter.entity_id).state), 0)
        await light.async_turn_on()
        await hass.async_block_till_done()
        self.assertEqual(float(hass.states.get(meter.entity_id).state), 10)
        print('UNRELATED_APPLY_INSPECT_INVERSE_HISTORY_AND_PC_OK', flush=True)
        selections = [('pc_source', {light.entity_id:'light.b3_pc_changed'}),
                      ('pc_meter', {meter.entity_id:'sensor.b3_pc_changed'})]
        # Exercise the actual registered HA WebSocket and admin authorization.
        from aiohttp import ClientSession
        from homeassistant.auth.const import GROUP_ID_ADMIN
        self.assertTrue(await async_setup_component(hass, 'websocket_api', {}))
        ws_module = self.module('websocket_api')
        ws_module.async_register(hass)
        user = await hass.auth.async_create_user('PC QA admin', group_ids=[GROUP_ID_ADMIN])
        token = await hass.auth.async_create_refresh_token(user, client_id='https://renamer.invalid/pc-safe-qa')
        self.addCleanup(hass.auth.async_remove_refresh_token, token)
        access = hass.auth.async_create_access_token(token, remote_ip='127.0.0.1')
        async with ClientSession() as client:
            async with client.ws_connect('http://127.0.0.1:' + str(hass.http.server_port) + '/api/websocket') as ws:
                self.assertEqual((await ws.receive_json(timeout=10))['type'], 'auth_required')
                await ws.send_json({'type':'auth', 'access_token':access})
                self.assertEqual((await ws.receive_json(timeout=10))['type'], 'auth_ok')
                for ident, (label, selection) in enumerate(selections, 1):
                    before = await self._flush_documents()
                    config = (root / 'configuration.yaml').read_bytes()
                    template = (root / 'template.yaml').read_bytes()
                    old, new = next(iter(selection.items()))
                    await ws.send_json({'id':ident, 'type':'ha_entity_renamer/prepare',
                        'entities':[{'entity_id':old, 'new_entity_id':new}]})
                    response = await ws.receive_json(timeout=180)
                    self.assertFalse(response['success'], response)
                    self.assertEqual(response['error']['code'], 'unsupported_powercalc_scope', response)
                    self.assertEqual(await self._flush_documents(), before)
                    self.assertEqual((root / 'configuration.yaml').read_bytes(), config)
                    self.assertEqual((root / 'template.yaml').read_bytes(), template)
                    self.assertIsNotNone(self.f.entity.async_get(old))
                    self.assertIsNone(self.f.entity.async_get(new))
                    print('REAL_WS_REFUSAL', label, response['error']['code'], 'NO_EFFECT', flush=True)
