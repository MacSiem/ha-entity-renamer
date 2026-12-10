"""Re-add device checks accept the Core 2026.11+ DeviceInfo dataclass.

Core 2026.11 replaced the DeviceInfo TypedDict with a dataclass that keeps a
deprecated mapping layer and has no __iter__. The re-add check must read its
set fields through as_dict(), keep refusing unknown fields, and accept
suggested_area/via_device only when re-add leaves the device row unchanged.
Runs without Home Assistant: the Core modules are replaced by minimal fakes.
"""
import asyncio
from dataclasses import dataclass, field
import sys
import types
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

_UNDEFINED = object()


class _Mapping:
    """The 2026.11 compatibility layer: no iteration, mapping use is deprecated."""
    __iter__ = None
    deprecated_calls = []

    def __getitem__(self, key):
        type(self).deprecated_calls.append(('getitem', key))
        value = getattr(self, key, _UNDEFINED)
        if value is _UNDEFINED:
            raise KeyError(key)
        return value

    def keys(self):
        type(self).deprecated_calls.append(('keys', None))
        return tuple(self.as_dict())

    def get(self, key, default=None):
        type(self).deprecated_calls.append(('get', key))
        return self.as_dict().get(key, default)

    def as_dict(self):
        return {name: value for name, value in vars_of(self).items() if value is not _UNDEFINED}


def vars_of(obj):
    return {name: getattr(obj, name) for name in obj.__dataclass_fields__}


@dataclass(eq=False)
class DeviceInfo(_Mapping):
    identifiers: object = _UNDEFINED
    connections: object = _UNDEFINED
    name: object = _UNDEFINED
    manufacturer: object = _UNDEFINED
    suggested_area: object = _UNDEFINED
    via_device: object = _UNDEFINED
    via_device_id: object = _UNDEFINED
    translation_key: object = _UNDEFINED


@dataclass(eq=False)
class ChildDeviceInfo(_Mapping):
    identifiers: object = _UNDEFINED
    parent_device_id: object = _UNDEFINED


def _fake_core(version, registry, entity_registry, *, dataclass_info=True):
    ha = types.ModuleType('homeassistant')
    const = types.ModuleType('homeassistant.const')
    const.__version__ = version
    helpers = types.ModuleType('homeassistant.helpers')
    dr = types.ModuleType('homeassistant.helpers.device_registry')
    dr.async_get = lambda hass: registry
    if dataclass_info:
        dr.DeviceInfo, dr.ChildDeviceInfo = DeviceInfo, ChildDeviceInfo
    else:
        dr.DeviceInfo = dict  # stands in for the TypedDict class of Core <= 2026.10
    er = types.ModuleType('homeassistant.helpers.entity_registry')
    er.async_get = lambda hass: entity_registry
    helpers.device_registry, helpers.entity_registry = dr, er
    ha.const, ha.helpers = const, helpers
    return {'homeassistant': ha, 'homeassistant.const': const,
            'homeassistant.helpers': helpers,
            'homeassistant.helpers.device_registry': dr,
            'homeassistant.helpers.entity_registry': er}


class _Registry:
    def __init__(self, devices):
        self.devices = {device.id: device for device in devices}

    def async_get(self, device_id):
        return self.devices.get(device_id)

    def async_get_devices(self, *, identifiers=None, connections=None, config_entry_id=None):
        return [device for device in self.devices.values()
                if (identifiers or set()) & device.identifiers
                or (connections or set()) & device.connections]

    def async_get_device(self, identifiers=None, connections=None):
        hits = _Registry.async_get_devices(self, identifiers=identifiers, connections=connections)
        return hits[0] if hits else None


class _LegacyRegistry(_Registry):
    """Core 2025.6: identifiers are global, no async_get_devices."""
    @property
    def async_get_devices(self):
        raise AttributeError('async_get_devices')


def _device(device_id, identifiers, **extra):
    values = dict(id=device_id, identifiers=identifiers, connections=set(),
                  config_entry_id='entry', config_entries={'entry'},
                  is_composite_device=False, name='Bed Light', manufacturer=None,
                  area_id=None, via_device_id=None)
    values.update(extra)
    return SimpleNamespace(**values)


class DeviceInfoReaddTests(unittest.TestCase):
    ident = {('demo', 'light_1')}

    def run_check(self, info, *, device=None, others=(), version='2026.11.1',
                  dataclass_info=True, per_entry=True):
        from custom_components.ha_entity_renamer.native_name_observers import NativeNameObserver
        device = device or _device('dev', self.ident)
        registry = (_Registry if per_entry else _LegacyRegistry)([device, *others])
        row = SimpleNamespace(id='uuid', device_id='dev', config_entry_id='entry',
                              disabled_by=None)
        entity_registry = SimpleNamespace(async_get=lambda entity_id: row)
        entity = SimpleNamespace(device_info=info, platform=SimpleNamespace(
            config_entry=SimpleNamespace(entry_id='entry')))
        observer = object.__new__(NativeNameObserver)
        observer.hass = object()
        observer._object = lambda r: entity
        change = SimpleNamespace(before={'entity_id': 'light.bed_light'},
                                 after={'entity_id': 'light.bed_light_e6'},
                                 identity='uuid', runtime_before_json=None)
        with patch.dict(sys.modules, _fake_core(version, registry, entity_registry,
                                                dataclass_info=dataclass_info)):
            observer.verify_readd_device(change)

    def assertRefused(self, code, info, **kwargs):
        from custom_components.ha_entity_renamer.helper_observers import ObservationUnavailable
        with self.assertRaisesRegex(ObservationUnavailable, code):
            self.run_check(info, **kwargs)

    def setUp(self):
        _Mapping.deprecated_calls.clear()

    def test_dataclass_device_info_is_read_through_as_dict(self):
        for version in ('2026.11.1', '2026.11.3', '2026.12.0'):
            self.run_check(DeviceInfo(identifiers=self.ident, name='Bed Light'), version=version)
        self.assertEqual(_Mapping.deprecated_calls, [])

    def test_plain_dict_of_older_core_still_accepted(self):
        for version in ('2025.6.0', '2026.10.4'):
            self.run_check({'identifiers': self.ident, 'name': 'Bed Light'},
                           version=version, dataclass_info=False, per_entry=version != '2025.6.0')

    def test_unknown_and_translated_fields_still_refused(self):
        self.assertRefused('readd_device_info_unsupported',
                           DeviceInfo(identifiers=self.ident, translation_key='bed'))
        self.assertRefused('readd_device_info_unsupported',
                           {'identifiers': self.ident, 'default_name': 'Bed'},
                           dataclass_info=False)
        self.assertRefused('readd_device_info_unsupported',
                           DeviceInfo(identifiers=self.ident, via_device=('demo', 'hub'),
                                      via_device_id='hub'))

    def test_child_device_info_and_foreign_mapping_refused(self):
        self.assertRefused('readd_device_info_missing',
                           ChildDeviceInfo(identifiers=self.ident, parent_device_id='hub'))
        self.assertRefused('readd_device_info_missing', SimpleNamespace(identifiers=self.ident))
        self.assertRefused('readd_device_info_missing', None)

    def test_metadata_mismatch_from_dataclass_refused(self):
        self.assertRefused('readd_device_metadata_changed',
                           DeviceInfo(identifiers=self.ident, name='Other'))

    def test_via_device_accepted_only_when_it_resolves_to_current_link(self):
        hub = _device('hub', {('demo', 'hub')}, name='Hub')
        linked = _device('dev', self.ident, via_device_id='hub')
        info = lambda: DeviceInfo(identifiers=self.ident, via_device=('demo', 'hub'))
        self.run_check(info(), device=linked, others=[hub])
        self.run_check({'identifiers': self.ident, 'via_device': ('demo', 'hub')},
                       device=linked, others=[hub], version='2025.6.0',
                       dataclass_info=False, per_entry=False)
        self.run_check(DeviceInfo(identifiers=self.ident, via_device_id='hub'),
                       device=linked, others=[hub])
        # Unlinked, linked elsewhere, missing or ambiguous hub: re-add would change it.
        self.assertRefused('readd_device_via_changed', info(), others=[hub])
        self.assertRefused('readd_device_via_changed', info(),
                           device=_device('dev', self.ident, via_device_id='x'), others=[hub])
        self.assertRefused('readd_device_via_changed', info(), device=linked)
        twin = _device('hub2', {('demo', 'hub')}, config_entry_id='other')
        self.assertRefused('readd_device_via_changed', info(), device=linked, others=[hub, twin])
        self.assertRefused('readd_device_metadata_changed',
                           DeviceInfo(identifiers=self.ident, via_device_id='x'),
                           device=linked, others=[hub])
        self.assertRefused('readd_device_via_changed',
                           DeviceInfo(identifiers=self.ident, via_device=None), device=linked)
        self.run_check(DeviceInfo(identifiers=self.ident, via_device=None))

    def test_suggested_area_only_when_device_already_has_an_area(self):
        with_area = _device('dev', self.ident, area_id='bedroom')
        self.run_check(DeviceInfo(identifiers=self.ident, suggested_area='Bedroom'),
                       device=with_area)
        self.run_check({'identifiers': self.ident, 'suggested_area': 'Bedroom'},
                       device=with_area, version='2025.6.0', dataclass_info=False,
                       per_entry=False)
        self.run_check(DeviceInfo(identifiers=self.ident, suggested_area=None))
        # Core 2025.6 would assign an area to a device without one.
        self.assertRefused('readd_device_area_unverified',
                           DeviceInfo(identifiers=self.ident, suggested_area='Bedroom'))
        self.assertRefused('readd_device_info_unsupported',
                           DeviceInfo(identifiers=self.ident, suggested_area=42),
                           device=with_area)


class UnsupportedCorePrepareTests(unittest.TestCase):
    def test_prepare_below_minimum_refuses_with_typed_reason(self):
        vol = MagicMock()
        ha = types.ModuleType('homeassistant')
        const = types.ModuleType('homeassistant.const')
        components = types.ModuleType('homeassistant.components')
        ws = types.ModuleType('homeassistant.components.websocket_api')
        core = types.ModuleType('homeassistant.core')
        ws.websocket_command = lambda schema: (lambda f: f)
        ws.require_admin = ws.async_response = core.callback = lambda f: f
        components.websocket_api = ws
        modules = {'voluptuous': vol, 'homeassistant': ha, 'homeassistant.const': const,
                   'homeassistant.components': components,
                   'homeassistant.components.websocket_api': ws, 'homeassistant.core': core}
        saved = {name: module for name, module in sys.modules.items()
                 if name.startswith('custom_components.ha_entity_renamer')}
        try:
            for name in saved:
                del sys.modules[name]
            for version, supported in (('2024.7.0', False), ('2026.11.3', True)):
                const.__version__ = version
                with patch.dict(sys.modules, modules):
                    import custom_components.ha_entity_renamer as backend
                    from custom_components.ha_entity_renamer import websocket_api as api
                    runtime = backend.Runtime('fixture', object(), object())
                    runtime.loaded, runtime.unloading = True, False
                    runtime.native_yaml_prepare = MagicMock(side_effect=AssertionError('effect'))
                    hass = SimpleNamespace(data={backend.DATA_RUNTIME: runtime})
                    sent = []
                    connection = SimpleNamespace(
                        user=SimpleNamespace(id='admin', is_admin=True, is_active=True),
                        send_error=lambda *args: sent.append(('error',) + args[1:]),
                        send_result=lambda *args: sent.append(('result',) + args[1:]))
                    message = {'id': 1, 'entities': [{'entity_id': 'light.a',
                                                      'new_entity_id': 'light.b'}]}
                    authority = MagicMock(side_effect=AssertionError('reached review'))
                    with patch.object(api, '_recovery_authority', authority):
                        try:
                            asyncio.run(api.ws_prepare(hass, connection, message))
                        except AssertionError:
                            sent.append(('reached',))
                    if supported:
                        self.assertEqual(sent, [('reached',)])
                    else:
                        self.assertEqual(sent[0][:2], ('error', 'unsupported_core_version'))
                        self.assertIn('not supported', sent[0][2])
                        authority.assert_not_called()
                        runtime.native_yaml_prepare.assert_not_called()
                for name in [n for n in sys.modules
                             if n.startswith('custom_components.ha_entity_renamer')]:
                    del sys.modules[name]
        finally:
            sys.modules.update(saved)

    def test_card_shows_bilingual_text_for_the_typed_reason(self):
        from pathlib import Path
        js = (Path(__file__).resolve().parents[1]
              / 'custom_components/ha_entity_renamer/www/ha-entity-renamer.js').read_text()
        self.assertIn("'unsupported_script_state_trigger', 'unsupported_core_version'].includes", js)
        self.assertIn("m.refusalCode === 'unsupported_core_version' ? this._migrationText("
                      "'This Home Assistant version is below the minimum", js)
        self.assertIn('Ta wersja Home Assistant jest starsza niż minimalna', js)


if __name__ == '__main__':
    unittest.main()
