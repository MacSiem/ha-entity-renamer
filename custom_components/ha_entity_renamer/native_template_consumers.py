"""Actual native Template numeric state and literal binary consumers, read-only.

No setup/render/refresh/reload/callback execution, native field/cache writes or
new authority. Runtime and original source semantics are separate row facts.
All other platforms/coordinators/source/registry/entry rows stay visible UNKNOWN.
Product apply, source-ID window/recovery and full family acceptance are outside.
"""
from __future__ import annotations
import asyncio
from collections import defaultdict
from dataclasses import dataclass, replace
from functools import partial
import hashlib
from importlib import import_module
import inspect
import json
import sys
from pathlib import Path
from types import CodeType, FunctionType, ModuleType

from .yaml_validation_worker import (_fingerprint, simple_template_sensor_semantics,
    simple_template_binary_semantics, _qualified_binary_expression)
from .yaml_runtime_observer import _pending_native_work, _registered_bus_remove
from .native_unload_code_proof import prove_methods, unchanged

_PINS = {'2025.6.0': {'components/template/__init__.py': 'ecbdfe7f1f184c80aa6957f587ec620eebc20b4dea4b5b4273ecc0086df4c266',
              'components/template/config.py': '7812160415ae318e2471ccf69547881cd0dba8e6daec82788d9dbd8d0daa8b32',
              'components/template/const.py': '10ba59c707e50bbcae280cc883ee2bdec862e3d879128bc81bc5750b296f9d58',
              'components/template/coordinator.py': 'c5d22bee2f398b30d62144b88f60f2995d9c8854ca9b5069704ee506f61432a0',
              'components/template/entity.py': 'dbbf7dfd8c9cacbf1bad6ba206912acd58badae67bbf4f92fa642ccd08041b60',
              'components/template/helpers.py': '6e4a4f4974f2b22aca91872827e9510e8b09071e0f3ff7824c4acfa7d64827a1',
              'components/template/sensor.py': '6b71e5a605291cf925a435ebcfa70827a3dc9c624839b40156f0ee71a740e0ab',
              'components/template/template_entity.py': '7863a9a3e480fbe84f76326289d6d97a5eef4caf1b92c5caf21ada23134034f6',
              'components/template/trigger_entity.py': 'f3833cae8a749b0869453d0822fd4a58968a8d6ad42655ea602cdbf012a5e3b9',
              'helpers/entity_platform.py': 'e1c976af7fb673fe3b5cf1c62be032c0d0e1740253bff65a528a9503ffca0ed6',
              'helpers/event.py': 'd5e21c38afd9eafe566724b8db34ea2e87eaa8d6dc10c1719a82f5d90d43260e',
              'helpers/trigger_template_entity.py': 'e30cd232e71b644610c0fded1618e5c23f2f373616af6a8fccb6b9822345a3b1'},
 '2026.10.2': {'components/template/__init__.py': '33e9338f4bbc17c4e3be3f2383027ed63e6669a0679deec7a2e0b2f016a649ad',
               'components/template/config.py': '82eeafd970eff28f66cb88a9a36e0f939597bea4425827b10dac75a1cdc2670d',
               'components/template/const.py': 'ca3eaf720c5cb96985945ec68f3b7e5d0e9ad7af4d86f8f3f6ecb2ab2ed3e062',
               'components/template/coordinator.py': 'e249458544f1c17e3b9c90ed246912d51795f8e7623ffdcc92abeba77f25c593',
               'components/template/entity.py': '5904e1e43ed8812ed3ab72ded61a2bf7e7aa9941a6d52b1409609cfceb8a3ea3',
               'components/template/helpers.py': 'a214dd203972f939e1460e82521758819e9482ecf0d66d84ce9792ad7f8c0bff',
               'components/template/sensor.py': '171f6df16a272d352d0afe62cc35b9590f160c3e37180ab36dfb9afcdd49fb25',
               'components/template/template_entity.py': '904c82d89b83b0cc097dbb482b50407a7d3dfa9109af1f468ca48420cf496d15',
               'components/template/trigger_entity.py': 'c967d35e72be6b0ccbda3edbc45fceb2289822456028fb7723f00de39b37d21b',
               'helpers/entity_platform.py': '776e21f2ef16715b17e34fe27da33a3d30042b27988d75aaf5461ddcf736b09e',
               'helpers/event.py': 'caafbdd2437c4912e21dceca588577f24270a743e80a217e308175818de9e269',
               'helpers/trigger_template_entity.py': 'f6411c6e1a65683e5427667358f7f5033cbad34ec5d32e6f84746a60e52c1b14'}, '2026.10.4': {'components/template/__init__.py': '33e9338f4bbc17c4e3be3f2383027ed63e6669a0679deec7a2e0b2f016a649ad',
               'components/template/config.py': '82eeafd970eff28f66cb88a9a36e0f939597bea4425827b10dac75a1cdc2670d',
               'components/template/const.py': 'ca3eaf720c5cb96985945ec68f3b7e5d0e9ad7af4d86f8f3f6ecb2ab2ed3e062',
               'components/template/coordinator.py': 'e249458544f1c17e3b9c90ed246912d51795f8e7623ffdcc92abeba77f25c593',
               'components/template/entity.py': '5904e1e43ed8812ed3ab72ded61a2bf7e7aa9941a6d52b1409609cfceb8a3ea3',
               'components/template/helpers.py': 'a214dd203972f939e1460e82521758819e9482ecf0d66d84ce9792ad7f8c0bff',
               'components/template/sensor.py': '171f6df16a272d352d0afe62cc35b9590f160c3e37180ab36dfb9afcdd49fb25',
               'components/template/template_entity.py': '904c82d89b83b0cc097dbb482b50407a7d3dfa9109af1f468ca48420cf496d15',
               'components/template/trigger_entity.py': 'c967d35e72be6b0ccbda3edbc45fceb2289822456028fb7723f00de39b37d21b',
               'helpers/entity_platform.py': '776e21f2ef16715b17e34fe27da33a3d30042b27988d75aaf5461ddcf736b09e',
               'helpers/event.py': 'caafbdd2437c4912e21dceca588577f24270a743e80a217e308175818de9e269',
               'helpers/trigger_template_entity.py': 'f6411c6e1a65683e5427667358f7f5033cbad34ec5d32e6f84746a60e52c1b14'}}


_BINARY_PINS = {
    '2025.6.0': {
        'components/template/binary_sensor.py': 'bbe0f0b272f8173a5a09386752778ec758ae79f2ecf0e66ecc9d2e0fa31c15a7',
        'helpers/config_validation.py': '74ae0ebe29be4d28bc9ab31c5352599e2eccdc31bd534cb40d1b07f3765ce8ea'},
    '2026.10.2': {
        'components/template/binary_sensor.py': 'b3e86b88a258760edbdcad2a79e929ee77346888d8d7ff793f1bb97003e3c857',
        'helpers/template/helpers.py': '2f4796b9d35516ab9c39498365d4fcf843ebd3334ac9c1b07000d7811d706c67',
        'helpers/config_validation.py': '78776d1584e83ec05c97dc138cbaf343233f0293597dda4eb1872106ecb97d0c'}, '2026.10.4': {
        'components/template/binary_sensor.py': 'b3e86b88a258760edbdcad2a79e929ee77346888d8d7ff793f1bb97003e3c857',
        'helpers/template/helpers.py': '2f4796b9d35516ab9c39498365d4fcf843ebd3334ac9c1b07000d7811d706c67',
        'helpers/config_validation.py': '78776d1584e83ec05c97dc138cbaf343233f0293597dda4eb1872106ecb97d0c'},
}


# Exact source manifests for Core 11; native code and object proofs remain mandatory.
_PINS['2026.11.0'] = {'components/template/__init__.py': '7825d7ed9cac2cc68b841e2f92b2ffdc7fbcf4a920ceaa24c3ed8728b9e132d4', 'components/template/config.py': 'a9b48704ea285990bc0b64c7aa6068b01132f689afcd376292df266df95cf6f0', 'components/template/const.py': 'd4e9815e9b289b3145191c05fa9fce3eccb02b5d8e3bd588e9c5666b05650deb', 'components/template/coordinator.py': '891ea9e02465a391ec9a6a54052a6cb058d27fa5eb3a6ac3daced6b279a40eb4', 'components/template/entity.py': 'b03431e40c9b46995dda5f28e6a78b6f7bf2cd8810887a0a6dd772f7d8048013', 'components/template/helpers.py': '1da6e0b6eb88e8f9ac6f37975aa93345a6429ccba3ae4976014b7e5b6ec011fc', 'components/template/sensor.py': '1ac9fc43f239ea509d349df35bf909abeeaaae4cd8c2fa398cb5701919eb5959', 'components/template/template_entity.py': '112057244c66f84b864c83349786d3ef2c3d5ff073a6985f640948db8489f5fe', 'components/template/trigger_entity.py': 'c8859d37c2401554b4caefab33affad54e8ebff979d990b4540577d2c340f0e4', 'helpers/entity_platform.py': '18014aa32bd7b1f0a80044166d9a88d7250a96120d9a62116de6f13a318121c8', 'helpers/event.py': '35a453cdc015a58ce9e49f2dec4da042babd261930a758eac97a7c2138ba0960', 'helpers/trigger_template_entity.py': '1f9029b673fb03839194a88277a40fd744385a89547825d818de6b0e39771e08'}
_BINARY_PINS['2026.11.0'] = {'components/template/binary_sensor.py': 'd999778cef40daf158661c2a9c88dae37dff8aacd1af40f2fdac8d013e59f7b8', 'helpers/template/helpers.py': '2f4796b9d35516ab9c39498365d4fcf843ebd3334ac9c1b07000d7811d706c67', 'helpers/config_validation.py': 'ab472221aaac1bb03652ec48f47591580f8f14d0bd0f1e4bc9926bc39b6a6f08'}


def native_coordinators(hass):
    from homeassistant.const import __version__
    if __version__ in ('2026.11.0', '2026.11.1', '2026.12.0b3'):
        from homeassistant.components.template.helpers import DATA_COORDINATORS
    else:
        from homeassistant.components.template import DATA_COORDINATORS
    return hass.data.get(DATA_COORDINATORS, ())


class TemplateConsumerError(ValueError):
    pass


def _need(value, reason):
    if not value:
        raise TemplateConsumerError(reason) from None


def _bound(value, owner, function):
    return (getattr(value, '__self__', None) is owner
            and getattr(value, '__func__', None) is function)


def _codes(code):
    yield code
    for child in code.co_consts:
        if type(child) is CodeType:
            yield from _codes(child)


@dataclass(frozen=True)
class TemplateConsumerRow:
    kind: str
    platform: str
    key: str | None
    entry_id: str | None = None
    entity_id: str | None = None
    registry_id: str | None = None
    consumer_verified: bool = False
    source_verified: bool = False
    semantic_sha256: str | None = None
    dependencies: tuple[str, ...] = ()
    reason: str = 'runtime_variant_unverified'


def _cleanup_entity_owned(version):
    return version in ('2026.11.0', '2026.11.1', '2026.12.0b3')


def _cleanup_index(native, entity, tracker):
    """Bind the one actual native tracker cleanup without calling it."""
    from homeassistant.components.template.template_entity import TemplateEntity
    from homeassistant.helpers.event import TrackTemplateResultInfo
    _need(entity._template_result_info is tracker and type(entity._on_remove) is list,
          'native_cleanup_owner_changed')
    owner, method = ((entity, TemplateEntity._async_remove_template_result_info)
                     if _cleanup_entity_owned(native.version) else
                     (tracker, TrackTemplateResultInfo.async_remove))
    matches = [(i, callback) for i, callback in enumerate(entity._on_remove)
               if _bound(callback, owner, method)]
    _need(len(matches) == 1, 'native_cleanup_owner_changed')
    return matches[0]


@dataclass(frozen=True)
class TemplateConsumers:
    version: str
    evidence_sha256: str
    rows: tuple[TemplateConsumerRow, ...]
    tokens: tuple

    @property
    def migration_ready(self):
        return False

    @property
    def family_complete(self):
        return False  # this component supplies row proofs, no whole-family gate


# Source pins are private to the ordinary b3 state-program adapter.
_B3_PLAIN_PINS = {
    'components/sensor/__init__.py': 'c32317e129eefa68737de087264f046bfd719475d8761f74646b3dd0ef2c5cf2',
    'components/sensor/entity.py': '1cdd530e0b132fb5dba362eeadf2ff31516e0dbdbcfec5faccdc8a88b350c264',
    'components/template/__init__.py': '6c8dcf4948b09e71a12232f14db6cba5bcdab11a7066cc2e89c1c209f4404ccb',
    'components/template/binary_sensor.py': '69d005a8bd1dc0efbe94817943f58acf7229a2e6e263f6b04af7da409b35699a',
    'components/template/config.py': 'fe11086ea475f53fd5a38b8a030f3faeef918d6e49a26d510af93ecd30a6efab',
    'components/template/const.py': '66139473e9d8139b3641bc473ab3b9499701d2985449d2b90f5451e70959fc80',
    'components/template/coordinator.py': 'e154d39eea81966548e58e04b2d34c7099a9ddc3188333e27c5eaa0b640c64ff',
    'components/template/entity.py': '9e666c3f2469edbedc16026e98e3331e3da7a2b56bc75b210d86f3c87c6c0c2a',
    'components/template/helpers.py': '1da6e0b6eb88e8f9ac6f37975aa93345a6429ccba3ae4976014b7e5b6ec011fc',
    'components/template/sensor.py': '933ec3976e0ad3e76a762a70aa46adb65bf64cd8710854604f575bb4eb0f291c',
    'components/template/template_entity.py': '4897195f323a8682386149a7d4f66a344c27b188a7c854ba1564ad9172fc6ff8',
    'components/template/trigger_entity.py': 'c1aabb0fa5e853b334416d2c7aae40ba1518e3750ec89b09978c6ec3fcf16660',
    'config_entries.py': '7b8886fb2d1f6b18040f24a249cb24a7a97a73d1962055b8f07501d7011e412e',
    'core.py': 'cf2ec4cc9c72ec948b16f3aed56eb0d4525a5bebfb6765a3ab37f5d24d2f4ed9',
    'helpers/config_validation.py': '2cbba2fff6f0d7e3e8806cd1f88fbcf12f88883993be38276ffc3879c5cc1ccc',
    'helpers/entity.py': '95ec598d5e7a83a45896e9aa7748bfa50893801d06d2e74ca9b95da7a2bd9fba',
    'helpers/entity_platform.py': '54de3720b12213c52f6420fd0864406eedd97505390aba2cb643275998bb6eeb',
    'helpers/entity_registry.py': '67b3f80be09db891ec4fa24b531d5cf68f8a7baac0a3c9eebacd4f268b8ddc1b',
    'helpers/event.py': '35a453cdc015a58ce9e49f2dec4da042babd261930a758eac97a7c2138ba0960',
    'helpers/template/helpers.py': 'e3118ea005f49b0b07ac8639fbadb66a7c12b4830d7d37bff28f7570ef5c0604',
    'helpers/trigger_template_entity.py': '2743a744f188abdfbd0bac0456ae9e820ff7e7a8fcd46a28a1b06ff1bd714944',
}

def _b3_plain_program(program):
    """Qualify source data only; the root must separately authenticate its seal."""
    from .template_state_program import StateConfigProgram, _pairs
    _need(type(program) is StateConfigProgram, 'native_plain_program_required')
    try:
        before, after = json.loads(program.original_json), json.loads(program.candidate_json)
        for doc in (before, after):
            _need(type(doc) is dict and set(doc) == {'profile', 'rows', 'inventory'}
                  and doc['profile'] == 'template_state_config_program_v1'
                  and type(doc['rows']) is list and len(doc['rows']) == 1, 'native_plain_program_scope')
            domain, key, semantic = doc['rows'][0]
            _need(domain == 'template.sensor' and type(key) is str
                  and type(semantic) is list and len(semantic) == 4
                  and semantic[:2] == ['template_state_entity_v3', 'sensor'], 'native_plain_program_scope')
            context, entity = dict(_pairs(semantic[2])), dict(_pairs(semantic[3]))
            _need(all(k == 'unique_id' or not v for k, v in context.items())
                  and set(entity) <= {'state', 'name', 'unique_id', 'unit_of_measurement',
                    'device_class', 'state_class', 'availability', 'attributes', 'icon', 'picture',
                    'variables', 'last_reset', 'device_id', 'default_entity_id', 'object_id',
                    'raw_configs', 'raw_blueprint_inputs'}
                  and all(not v for k, v in entity.items() if k not in ('state', 'name', 'unique_id', 'raw_configs'))
                  and all(type(entity.get(k)) is dict and set(entity[k]) == {'$template'}
                          and type(entity[k]['$template']) is str for k in ('state', 'name')),
                  'native_plain_program_scope')
            inventory = doc['inventory']
            _need(type(inventory) is list and len(inventory) == 2
                  and {row[0] for row in inventory} == {'template.state', 'template.sensor'}
                  and any(row[:2] == [domain, key] for row in inventory), 'native_plain_program_scope')
        _need(before['rows'][0][:2] == after['rows'][0][:2]
              and type(program.physical_keys) is tuple and set(program.physical_keys) <= {tuple(before['rows'][0][:2])}
              and len(program.source_locations) == 1
              and tuple(program.source_locations[0][:2]) == tuple(before['rows'][0][:2])
              and type(program.source_locations[0][2]) is str and program.source_locations[0][2].endswith('.yaml')
              and type(program.source_locations[0][3]) is int and program.source_locations[0][3] > 0
              and type(program.source_locations[0][4]) is str and len(program.source_locations[0][4]) == 64
              and json.loads(program.variable_locators_json) == []
              and [[d, k, semantic] for d, k, semantic, _ in program.rows(frozenset(dict(program.mapping)))] == after['rows'],
              'native_plain_program_scope')
    except (TypeError, KeyError, IndexError, json.JSONDecodeError):
        _need(False, 'native_plain_program_scope')


class _Native:
    def __init__(self, hass, *, state_program=None):
        from homeassistant.const import __version__
        from homeassistant.core import HomeAssistant
        from homeassistant.helpers import event, entity_platform as ep
        from homeassistant.components.template import template_entity as te, sensor, binary_sensor
        from homeassistant.helpers import template as ht, config_validation as cv
        from .native_utility_setup_audit import _SOURCES
        pin = '2026.11.0' if __version__ == '2026.11.1' else __version__
        b3_plain = __version__ == '2026.12.0b3' and state_program is not None
        if b3_plain:
            _b3_plain_program(state_program)
        _need(type(hass) is HomeAssistant and (pin in _PINS or b3_plain), 'native_runtime_unverified')
        self.hass, self.version = hass, __version__
        self.root = Path(import_module('homeassistant').__file__).resolve().parent
        self.pins = dict(_B3_PLAIN_PINS) if b3_plain else {**_SOURCES[pin], **_PINS[pin], **_BINARY_PINS[pin]}
        self.binary_module, self.template_module, self.cv = binary_sensor, ht, cv
        self.boolean_module = import_module('homeassistant.helpers.template' if __version__ == '2025.6.0'
                                            else 'homeassistant.helpers.template.helpers')
        from homeassistant.helpers.template import RenderInfo
        self.render_module = import_module(RenderInfo.__module__)
        self.pins.update({'helpers/template.py':
            '2e4afdb3e16a7e6339bd72966a5d9a6d1bff5e7c602797e20118a1a191944bf7'}
            if __version__ == '2025.6.0' else {'helpers/template/render_info.py':
            '259fba6cd34246e9a022dd67e9b9a5f5a041a307637b9cc15c74b7afd5249ca9'})
        self.switch = None
        if __version__ in ('2026.11.0', '2026.11.1'):
            from homeassistant.components.template import switch
            from homeassistant.helpers.script import Script
            self.switch = switch.StateSwitchEntity
            self.pins.update({'components/template/switch.py': '8599819b248e7c9783fb62eff18aefba0a93c8834f3e2a0524c30914d01a3452',
                              'helpers/script.py': '4e7e2e4ac0b2bb43e9f2d56c785e7851c7e01967eefb17e52ca1358ab9824efa',
                              'components/template/validators.py': '6d7e15265f62f6fd4711955a00419161173d831bb4f15ca908bcd3fd5facfa22'})
        self.sensor = (sensor.SensorTemplate if __version__ == '2025.6.0'
                       else sensor.StateSensorEntity)
        self.binary = (binary_sensor.BinarySensorTemplate if __version__ == '2025.6.0'
                       else binary_sensor.StateBinarySensorEntity)
        self.refs = [(self.sensor, '__init__'), (te.TemplateEntity, '__init__'),
            (te.TemplateEntity, '_async_template_startup'),
            (te.TemplateEntity, '_handle_results'),
            (te.TemplateEntity, 'add_template_attribute'),
            (te._TemplateAttribute, '__init__'),
            (te._TemplateAttribute, 'async_setup'),
            (te._TemplateAttribute, '_default_update'),
            (te._TemplateAttribute, 'handle_result'),
            (te.TemplateEntity, '_update_available'),
            (te.TemplateEntity, '_add_attribute_template'),
            (event.TrackTemplateResultInfo, '_render_template_if_ready'),
            (event.TrackTemplateResultInfo, '_apply_update'),
            (event.TrackTemplateResultInfo, '_super_template_as_boolean'),
            (event, '_render_infos_to_track_states'),
            (event, '_entities_domains_from_render_infos'),
            (event, '_render_infos_needs_all_listener'),
            (event.TrackTemplateResultInfo, '__init__'),
            (event.TrackTemplateResultInfo, 'async_setup'),
            (event.TrackTemplateResultInfo, '_refresh'),
            (event.TrackTemplateResultInfo, 'async_remove'),
            (event._TrackStateChangeFiltered, '__init__'),
            (event._TrackStateChangeFiltered, '_setup_entities_listener'),
            (event._TrackStateChangeFiltered, 'async_remove'),
            (event, '_async_track_state_change_event'),
            (event, '_async_track_event'), (event, '_remove_listener'),
            (event, '_async_dispatch_entity_id_event'), (ep, 'async_get_platforms')]
        if __version__ in ('2026.11.0', '2026.11.1', '2026.12.0b3'):
            self.refs += [(te.TemplateEntity, '_async_remove_template_result_info'),
                          (te.TemplateEntity, 'async_entity_id_changed')]
        if __version__ == '2025.6.0':
            self.refs += [(self.sensor, '_async_setup_templates'),
                          (self.sensor, '_update_state')]
        else:
            self.refs += [(te.TemplateEntity, 'setup_state_template'),
                          (sensor.AbstractTemplateSensor, '_validate_state')]
        self.refs += [(self.binary, '__init__'), (self.binary, '_update_state'),
                      (te.TemplateEntity, '_update_state'),
                      (te.TemplateEntity, '_async_setup_templates'),
                      (ht, 'result_as_boolean'), (self.boolean_module, 'forgiving_boolean'),
                      (cv, 'boolean')]
        if __version__ == '2025.6.0':
            self.refs += [(self.binary, '_async_setup_templates')]
        else:
            from homeassistant.components.template.entity import AbstractTemplateEntity
            self.refs += [(binary_sensor.AbstractTemplateBinarySensor, '__init__'),
                          (AbstractTemplateEntity, '__init__'),
                          (AbstractTemplateEntity, 'add_template'),
                          (te.TemplateEntity, 'setup_template')]
        self.refs += [(RenderInfo, '_filter_entities'), (RenderInfo, '_freeze'),
                      (RenderInfo, '_freeze_static'), (RenderInfo, '_freeze_sets'),
                      (self.render_module, '_true'), (self.render_module, '_false'),
                      (cv, 'string'), (cv, 'icon'), (cv, 'whitespace')]
        if self.switch is not None:
            self.refs += [(switch.StateSwitchEntity, '__init__'),
                          (switch.AbstractTemplateSwitch, '__init__'),
                          (switch.AbstractTemplateSwitch, 'async_turn_on'),
                          (switch.AbstractTemplateSwitch, 'async_turn_off'),
                          (AbstractTemplateEntity, 'add_script'), (Script, '__init__'),
                          (Script, 'async_run'), (Script, 'async_stop'), (Script, '_async_unload')]
        from .native_template_metadata import IconValidatorProof
        self.icon_proof = IconValidatorProof(self)
        self.methods, self.codes = prove_methods(self.root, self.pins, self.refs)

    def bindings(self):
        unchanged(self.refs, self.methods, self.codes)
        self.icon_proof.bindings()

    def sources(self):
        self.icon_proof.sources()
        for name, digest in self.pins.items():
            path = self.root / name
            _need(path.resolve() == path and hashlib.sha256(path.read_bytes()).hexdigest()
                  == digest, 'native_source_pin_changed')


def _live_sensor(native, entity):
    """Exact minimum/current semantic fields; no arbitrary _config={} fallback."""
    from homeassistant.components.template import template_entity as te
    from homeassistant.helpers.template import Template
    _need(type(entity) is native.sensor and entity._preview_callback is None,
          'native_state_sensor_required')
    _need(not entity._action_scripts and type(entity._run_variables) is dict
          and not entity._run_variables and entity._blueprint_inputs is None,
          'sensor_semantics_subset_unverified')
    if native.version == '2025.6.0':
        cfg = {'state': entity._template, 'name': entity._friendly_name_template,
            'availability': entity._availability_template,
            'attributes': entity._attribute_templates, 'icon': entity._icon_template,
            'picture': entity._entity_picture_template,
            'last_reset': entity._attr_last_reset_template,
            'unit_of_measurement': entity._attr_native_unit_of_measurement,
            'device_class': entity._attr_device_class, 'state_class': entity._attr_state_class}
        state_template = entity._template
    else:
        cfg = entity._config
        _need(set(entity._templates) == {'state'} | {name for name in ('availability', 'icon', 'picture')
                  if cfg.get(name) is not None}
              and entity._attribute_templates == (cfg.get('attributes') or None)
              and entity._attributes_template is None, 'sensor_semantics_subset_unverified')
        value = entity._templates['state']
        _need(value.attribute == '_attr_native_value'
              and value.template is cfg['state'] and value.validator is None
              and value.none_on_template_error is False, 'native_template_slot_changed')
        state_template = value.template
    semantic = simple_template_sensor_semantics(cfg)
    _need(type(state_template) is Template and state_template.hass is native.hass
          and entity._attr_name == semantic[2]
          and [entity._attr_native_unit_of_measurement, entity._attr_device_class,
               entity._attr_state_class] == semantic[3:6], 'native_semantic_field_changed')
    attrs = entity._template_attrs
    _need(type(attrs) is dict and state_template in attrs
          and type(attrs[state_template]) is list
          and sum(slot._attribute == '_attr_native_value' for slot in attrs[state_template]) == 1,
          'native_template_slots_changed')
    slot = next(slot for slot in attrs[state_template] if slot._attribute == '_attr_native_value')
    _need(type(slot) is te._TemplateAttribute and slot._entity is entity
          and slot._attribute == '_attr_native_value' and slot.template is state_template
          and slot.validator is None and slot.none_on_template_error is False,
          'native_template_slot_changed')
    callback = slot.on_update
    if native.version == '2025.6.0':
        _need(_bound(callback, entity, native.sensor._update_state), 'native_update_owner_changed')
    else:
        parent = te.TemplateEntity.setup_state_template.__code__
        _need(type(callback) is FunctionType and any(callback.__code__ is code
              for code in _codes(parent)) and callback.__qualname__ ==
              'TemplateEntity.setup_state_template.<locals>._update_state'
              and callback.__globals__ is vars(te)
              and callback.__defaults__ is None and callback.__kwdefaults__ is None
              and entity._templates['state'].on_update is callback,
              'native_update_owner_changed')
        cells = dict(zip(callback.__code__.co_freevars,
                         (cell.cell_contents for cell in callback.__closure__ or ())))
        _need(set(cells) == {'self', 'attribute', 'on_update', 'validator'}
              and cells['self'] is entity and cells['attribute'] == '_attr_native_value'
              and cells['on_update'] is None
              and _bound(cells['validator'], entity, type(entity)._validate_state),
              'native_update_owner_changed')
    from .native_template_metadata import metadata_slots
    metadata_slots(native, entity, cfg, state_template, slot)
    return semantic, state_template, slot


def _live_binary(native, entity):
    """Actual boolean source/body/slot proof; no renderer or state is executed."""
    from homeassistant.components.template import template_entity as te
    from homeassistant.helpers.template import Template
    _need(type(entity) is native.binary and entity._preview_callback is None
          and not entity._action_scripts and type(entity._run_variables) is dict
          and not entity._run_variables and entity._blueprint_inputs is None,
          'native_state_binary_required')
    _need(entity._attr_device_info is None
          and all(getattr(entity, name) is None for name in
                  ('_delay_on', '_delay_off', '_delay_cancel')),
          'binary_semantics_subset_unverified')
    if native.version == '2025.6.0':
        cfg = {'state': entity._template, 'name': entity._friendly_name_template,
            'device_class': entity._attr_device_class,
            'availability': entity._availability_template,
            'attributes': entity._attribute_templates, 'icon': entity._icon_template,
            'picture': entity._entity_picture_template,
            'delay_on': entity._delay_on_raw, 'delay_off': entity._delay_off_raw}
        attribute = '_state'
    else:
        cfg, attribute = entity._config, '_attr_is_on'
        _need(set(entity._templates) == {'state'} | {name for name in ('availability', 'icon', 'picture')
                  if cfg.get(name) is not None}
              and entity._attribute_templates == (cfg.get('attributes') or None)
              and entity._attributes_template is None,
              'binary_semantics_subset_unverified')
        value = entity._templates['state']
        _need(value.attribute == attribute and value.template is cfg['state']
              and value.validator is None and value.none_on_template_error is False,
              'native_binary_slot_changed')
    semantic = simple_template_binary_semantics(cfg)
    template = entity._template
    _need(type(template) is Template and template is cfg['state'] and template.hass is native.hass
          and entity._attr_name == semantic[2] and entity._attr_device_class == semantic[3]
          and (type(entity._attr_is_on) is bool or (entity._attr_available is False
                                                    and entity._attr_is_on is None)),
          'native_binary_semantics_changed')
    state = native.hass.states.get(entity.entity_id)
    _need(state is not None and state.state == ('unavailable' if not entity.available else
                                    ('on' if entity._attr_is_on else 'off')),
          'native_binary_state_changed')
    attrs = entity._template_attrs
    _need(type(attrs) is dict and template in attrs
          and type(attrs[template]) is list
          and sum(slot._attribute == attribute for slot in attrs[template]) == 1,
          'native_binary_slots_changed')
    slot = next(slot for slot in attrs[template] if slot._attribute == attribute)
    _need(type(slot) is te._TemplateAttribute and slot._entity is entity
          and slot._attribute == attribute and slot.template is template
          and slot.validator is None and slot.none_on_template_error is False,
          'native_binary_slot_changed')
    callback = slot.on_update
    if native.version == '2025.6.0':
        _need(_bound(callback, entity, native.binary._update_state), 'native_binary_update_changed')
    else:
        _need(type(callback) is FunctionType and any(callback.__code__ is code
              for code in _codes(te.TemplateEntity.setup_state_template.__code__))
              and callback.__qualname__ == 'TemplateEntity.setup_state_template.<locals>._update_state'
              and callback.__globals__ is vars(te)
              and callback.__defaults__ is None and callback.__kwdefaults__ is None
              and entity._templates['state'].on_update is callback,
              'native_binary_update_changed')
        cells = dict(zip(callback.__code__.co_freevars,
                         (cell.cell_contents for cell in callback.__closure__ or ())))
        _need(set(cells) == {'self', 'attribute', 'on_update', 'validator'}
              and cells['self'] is entity and cells['attribute'] == '_attr_is_on'
              and cells['validator'] is None
              and _bound(cells['on_update'], entity, native.binary._update_state),
              'native_binary_update_changed')
    # Source-pinned code plus the actual conversion aliases it dispatches to.
    ht, boolean = native.template_module, native.boolean_module
    _need(native.binary_module.template is ht
          and native.binary._update_state.__globals__ is vars(native.binary_module)
          and ht.result_as_boolean is boolean.result_as_boolean
          and boolean.result_as_boolean.__globals__ is vars(boolean)
          and boolean.result_as_boolean.__globals__['forgiving_boolean'] is boolean.forgiving_boolean
          and boolean.forgiving_boolean.__globals__ is vars(boolean)
          and native.cv.boolean.__globals__ is vars(native.cv),
          'native_binary_boolean_binding_changed')
    if native.version in ('2026.10.2', '2026.10.4', '2026.11.0', '2026.11.1'):
        _need(vars(boolean).get('cv') is native.cv,
              'native_binary_boolean_binding_changed')
    else:
        # Minimum's forgiving_boolean imports cv locally on each conversion.
        # Its proven function globals do not pin that package/import alias.
        helpers = sys.modules.get('homeassistant.helpers')
        _need(type(helpers) is ModuleType
              and vars(helpers).get('config_validation') is native.cv
              and sys.modules.get('homeassistant.helpers.config_validation') is native.cv,
              'native_binary_boolean_binding_changed')
    from .native_template_metadata import metadata_slots
    metadata_slots(native, entity, cfg, template, slot)
    return semantic, template, slot


def _registration(native, entity, template):
    """Actual detach -> keyed callbacks -> shared bus dispatcher/filter graph."""
    if (len(entity._template_attrs) != 1 or entity._availability_template is not None
            or sum(len(slots) for slots in entity._template_attrs.values()) != 1):
        from .native_template_metadata import registration
        return registration(native, entity, template)
    from homeassistant.core import HassJob
    from homeassistant.helpers import event
    from homeassistant.helpers.template import TemplateStateFromEntityId, RenderInfo
    from homeassistant.components.template.template_entity import TemplateEntity
    hass, info = native.hass, entity._template_result_info
    _need(type(info) is event.TrackTemplateResultInfo and info.hass is hass
          and type(info._job) is HassJob
          and _bound(info._job.target, entity, TemplateEntity._handle_results)
          and not info._has_super_template and not info._time_listeners,
          'native_tracker_owner_changed')
    tracks = info._track_templates
    _need(len(tracks) == 1 and type(tracks[0]) is event.TrackTemplate
          and tracks[0].template is template and tracks[0].rate_limit is None,
          'native_tracked_template_changed')
    variables = tracks[0].variables
    _need(type(variables) is dict and set(variables) == {'this'}
          and type(variables['this']) is TemplateStateFromEntityId
          and variables['this']._hass is hass
          and variables['this']._entity_id == entity.entity_id,
          'native_template_variables_changed')
    _need(set(info._info) == {template}, 'native_render_info_changed')
    render = info._info[template]
    _need(type(render) is RenderInfo and render.template is template
          and render.exception is None and not render.all_states
          and not render.all_states_lifecycle and not render.domains
          and not render.domains_lifecycle and not render.has_time
          and render.rate_limit is None and bool(render.entities),
          'native_dependencies_unverified')
    _need(_bound(render.filter, render, RenderInfo._filter_entities)
          and render.filter_lifecycle is native.render_module._false,
          'native_render_predicate_changed')
    filtered = info._track_state_changes
    _need(type(filtered) is event._TrackStateChangeFiltered and filtered.hass is hass
          and _bound(filtered._action, info, event.TrackTemplateResultInfo._refresh)
          and _bound(filtered._action_as_hassjob.target, info, event.TrackTemplateResultInfo._refresh),
          'native_filtered_tracker_changed')
    states = filtered._last_track_states
    dependencies = tuple(sorted(render.entities))
    _need(type(states) is event.TrackStates and not states.all_states and not states.domains
          and tuple(sorted(states.entities)) == dependencies,
          'native_dependencies_changed')
    _need(set(filtered._listeners) == {event._ENTITIES_LISTENER}, 'native_registration_missing')
    remove = filtered._listeners[event._ENTITIES_LISTENER]
    _need(type(remove) is partial and remove.func is event._remove_listener
          and not remove.keywords and len(remove.args) == 5, 'native_detach_changed')
    owner, tracker, keys, job, callbacks = remove.args
    _need(owner is hass and tracker is event._KEYED_TRACK_STATE_CHANGE
          and tuple(sorted(keys)) == dependencies and len(tuple(keys)) == len(dependencies)
          and type(job) is HassJob
          and _bound(job.target, info, event.TrackTemplateResultInfo._refresh),
          'native_registration_owner_changed')
    data = hass.data.get(tracker.key)
    _need(type(data) is event._KeyedEventData and data.callbacks is callbacks
          and type(callbacks) is defaultdict and callbacks.default_factory is list,
          'native_registration_missing')
    (bus_job, event_filter), bus_token = _registered_bus_remove(hass, data.listener, tracker.event_type)
    for actual, expected in ((bus_job.target, tracker.dispatcher_callable),
                             (event_filter, tracker.filter_callable)):
        _need(type(actual) is partial and actual.func is expected and not actual.keywords
              and len(actual.args) == 2 and actual.args[0] is hass
              and actual.args[1] is callbacks, 'native_dispatch_changed')
    for key in dependencies:
        _need(sum(value is job for value in callbacks.get(key, ())) == 1,
              'native_registration_missing')
    for key, members in callbacks.items():
        for member in members:
            if _bound(member.target, info, event.TrackTemplateResultInfo._refresh):
                _need(key in dependencies and member is job, 'native_registration_extra')
    # Native cleanup remains owned by this entity as well as present on the bus.
    _cleanup_index(native, entity, info)
    token = (id(entity), id(template), id(info), id(info._job), id(tracks[0]),
             id(variables), id(info._info), id(render), id(render.filter),
             id(render.filter_lifecycle), id(filtered), id(states),
             id(filtered._action_as_hassjob), id(remove), id(job), id(callbacks), bus_token)
    return dependencies, token


def _under(origin, parent):
    if origin.includes == parent.includes:
        return (origin.path == parent.path
                and origin.route[:len(parent.route)] == parent.route)
    prefix = len(parent.includes)
    return (origin.includes[:prefix] == parent.includes
        and len(origin.includes) > prefix
        and origin.includes[prefix].route[:len(parent.route)] == parent.route)


def _source_semantics(native, entity, registry_row, semantic, evidence, documents, *, platform='sensor'):
    """Compare against actual ORIGINAL full-three entry or sealed YAML hash."""
    from homeassistant.components.template import sensor
    if registry_row['config_entry_id'] is not None:
        _need(platform == 'sensor', 'binary_config_entry_unverified')
        entry_id = registry_row['config_entry_id']
        source = next((row for row in documents['core.config_entries']['entries']
                       if row['entry_id'] == entry_id), None)
        _need(source is not None and source['domain'] == 'template'
              and source['options'].get('template_type') == 'sensor'
              and entity.unique_id == entry_id, 'entry_source_identity_unverified')
        options = dict(source['options'])
        options.pop('template_type')
        if native.version in ('2026.10.2', '2026.10.4', '2026.11.0', '2026.11.1'):
            additional = options.pop('additional_options', None)
            if additional:
                options.update(additional)
            schema = sensor.SENSOR_CONFIG_ENTRY_SCHEMA
        else:
            schema = sensor.SENSOR_CONFIG_SCHEMA
        expected = simple_template_sensor_semantics(schema(options))
        return expected == semantic
    source = evidence.template_sources
    _need(source is not None and source.source_matched and source.rows is not None,
          'yaml_source_inventory_unverified')
    domain = 'template.' + platform
    definitions = [row for row in source.ledger.definitions
                   if row.domain == domain and row.native_key == entity.unique_id]
    _need(len(definitions) == 1, 'yaml_source_identity_unverified')
    blocks = [row for row in source.ledger.definitions if row.domain == 'template.state'
              and _under(definitions[0].origin, row.origin)]
    _need(len(blocks) == 1 and blocks[0].native_key is not None,
          'yaml_source_block_unverified')
    expected = next((row[2] for row in source.rows
                     if row[:2] == (domain, entity.unique_id)), None)
    actual = _fingerprint([domain, entity.unique_id,
                          [blocks[0].native_key, semantic]])
    return expected == actual


def _physical_native_metadata(native, entity, semantic, platform):
    """Complete exposed metadata for this UIDless stateless schema slice."""
    if semantic[0] in ('state_sensor_metadata_v2', 'state_binary_metadata_v2'):
        from .native_template_metadata import physical_metadata
        return physical_metadata(native, entity, semantic, platform)
    attributes = {'friendly_name': semantic[2]}
    fields = (('unit_of_measurement', 3), ('device_class', 4), ('state_class', 5))
    if platform == 'binary_sensor':
        fields = (('device_class', 3),)
    for name, index in fields:
        if semantic[index] is not None:
            attributes[name] = semantic[index]
    state = native.hass.states.get(entity.entity_id)
    _need(state is not None and dict(state.attributes) == attributes
          and entity.should_poll is False and entity.icon is None
          and entity.entity_picture is None and entity._attr_device_info is None
          and not entity._attr_extra_state_attributes,
          'yaml_physical_metadata_unverified')


def _physical_source_key(semantic, evidence, platform, *, key=None):
    """One sealed ORIGINAL/current-image signature, no live source adoption."""
    from .template_physical_identity import is_physical_definition
    source = evidence.template_sources
    _need(source is not None and source.source_matched and source.rows is not None,
          'yaml_source_inventory_unverified')
    domain = 'template.' + platform
    matches = []
    for definition in source.ledger.definitions:
        if (definition.domain != domain or not is_physical_definition(definition)
                or (key is not None and definition.native_key != key)):
            continue
        blocks = [row for row in source.ledger.definitions if row.domain == 'template.state'
                  and _under(definition.origin, row.origin)]
        _need(len(blocks) == 1 and blocks[0].native_key is not None,
              'yaml_source_block_unverified')
        expected = next((row[2] for row in source.rows
                         if row[:2] == (domain, definition.native_key)), None)
        actual = _fingerprint([domain, definition.native_key, [blocks[0].native_key, semantic]])
        if expected == actual:
            matches.append(definition.native_key)
    _need(len(matches) == 1, 'yaml_physical_semantic_bijection_unverified')
    return matches[0]


def _sample(native, evidence, observed, *, physical_identities=()):
    from homeassistant.config_entries import ConfigEntry, ConfigEntries
    from homeassistant.helpers import entity_platform as ep, entity_registry as er
    from homeassistant.components.template.coordinator import TriggerUpdateCoordinator
    from .native_utility_unload_audit import _row
    hass = native.hass
    _need(type(hass.config_entries) is ConfigEntries
          and not _pending_native_work(hass, ('template',)), 'native_template_unsettled')
    documents = {row.key: json.loads(row.manager_json) for row in observed.files}
    registry = hass.data.get(er.DATA_REGISTRY)
    _need(type(registry) is er.EntityRegistry, 'native_registry_missing')
    registry_rows = [r for r in documents['core.entity_registry']['entities']
                     if r['platform'] == 'template']
    original = {row['entity_id']: row for row in registry_rows}
    rows, tokens, live = [], [], set()
    for platform in ep.async_get_platforms(hass, 'template'):
        _need(type(platform) is ep.EntityPlatform and platform.hass is hass
              and platform.platform_name == 'template'
              and all(task.done() for task in platform._tasks), 'native_platform_unsettled')
        entry = platform.config_entry
        rows.append(TemplateConsumerRow('platform', platform.domain, None,
            entry.entry_id if entry is not None else None))
        tokens.append(('platform', id(platform), id(entry), tuple(sorted(platform.entities))))
        for key, entity in platform.entities.items():
            _need(key == entity.entity_id and entity.hass is hass and entity.platform is platform,
                  'native_entity_identity_changed')
            live.add(key)
            stored = original.get(key)
            row = registry.async_get(key)
            identity = None if row is None else row.id
            entry_id = entry.entry_id if entry is not None else None
            unique = None if stored is None else stored['unique_id']
            consumer, source_verified, semantic, dependencies = False, False, None, ()
            reason = 'runtime_variant_unverified'
            token = ('entity', id(entity), id(row))
            if ((platform.domain == 'sensor' and type(entity) is native.sensor)
                    or (platform.domain == 'binary_sensor' and type(entity) is native.binary)):
                try:
                    if entity.unique_id is None:
                        _need(entry is None and stored is None and row is None
                              and entity.registry_entry is None and hass.states.get(key) is not None,
                              'native_registryless_identity_unverified')
                        fixed = [source_key for domain, source_key, entity_id in physical_identities
                                 if domain == platform.domain and entity_id == key]
                        _need(len(fixed) <= 1, 'yaml_physical_identity_ambiguous')
                        unique = fixed[0] if fixed else None
                    else:
                        _need(stored is not None and type(row) is er.RegistryEntry
                              and _row(row) == stored and row.platform == 'template'
                              and row.disabled_by is None and row.config_entry_id == entry_id
                              and row.unique_id == entity.unique_id
                              and entity.registry_entry is row and hass.states.get(key) is not None,
                              'native_registry_identity_unverified')
                    if entry is not None:
                        _need(type(entry) is ConfigEntry and entry.domain == 'template'
                              and entry.state.value == 'loaded' and entry.disabled_by is None
                              and hass.config_entries.async_get_entry(entry_id) is entry,
                              'native_entry_identity_unverified')
                    semantic, template, slot = (_live_sensor(native, entity) if platform.domain == 'sensor'
                                                else _live_binary(native, entity))
                    dependencies, token = _registration(native, entity, template)
                    if platform.domain == 'binary_sensor':
                        _need(entry is None, 'binary_config_entry_unverified')
                        _need(set(_qualified_binary_expression(template.template)) <= set(dependencies),
                              'native_binary_dependencies_changed')
                    token += (id(slot), id(slot.on_update), id(entity._template_attrs),
                              id(entity._template_attrs[template]))
                    from .reference_planner import (plan_references, Context, Consumer, Scope, Syntax)
                    static = plan_references(template.template,
                        {key: key for key in dependencies},
                        Context(Consumer.TEMPLATE, (Scope((), Syntax.JINJA),)))
                    _need(not static.markers, 'template_dependency_scope_unverified')
                    if entity.unique_id is None or semantic[0] in (
                            'state_sensor_metadata_v2', 'state_binary_metadata_v2'):
                        _physical_native_metadata(native, entity, semantic, platform.domain)
                    consumer = True
                    if entity.unique_id is None:
                        unique = _physical_source_key(semantic, evidence, platform.domain, key=unique)
                        source_verified = True
                    else:
                        source_verified = _source_semantics(native, entity, stored,
                            semantic, evidence, documents, platform=platform.domain)
                    reason = 'verified' if source_verified else 'source_semantics_mismatch'
                except TemplateConsumerError as error:
                    reason = str(error)
                except Exception:
                    reason = 'native_consumer_unavailable'
            rows.append(TemplateConsumerRow('entity', platform.domain, unique, entry_id,
                key, identity, consumer, source_verified,
                None if semantic is None else _fingerprint(semantic), dependencies, reason))
            tokens.append(token)
    for row in registry_rows:
        if row['entity_id'] not in live:
            rows.append(TemplateConsumerRow('registry', row['entity_id'].split('.')[0],
                row['unique_id'], row['config_entry_id'], row['entity_id'], row['id'],
                reason='registry_disabled' if row['disabled_by'] is not None else 'runtime_missing'))
    for row in documents['core.config_entries']['entries']:
        if row['domain'] == 'template':
            entry = hass.config_entries.async_get_entry(row['entry_id'])
            rows.append(TemplateConsumerRow('entry', row['options'].get('template_type', ''),
                row['entry_id'], row['entry_id'], reason='entry_inventory_only'))
            tokens.append(('entry', id(entry)))
    coordinators = native_coordinators(hass)
    _need(type(coordinators) in (list, tuple), 'native_coordinator_inventory_unverified')
    for coordinator in coordinators:
        rows.append(TemplateConsumerRow('coordinator', 'template', None,
            reason='trigger_runtime_unverified'))
        digest = None
        if type(coordinator) is TriggerUpdateCoordinator:
            try:
                digest = _fingerprint(coordinator.config)
            except ValueError:
                pass  # unsupported coordinator remains visible UNKNOWN
        tokens.append(('coordinator', id(coordinator), digest))
    if evidence.template_sources is not None:
        for source in evidence.template_sources.ledger.definitions:
            rows.append(TemplateConsumerRow('source', source.domain, source.native_key,
                                           reason='physical_source_inventory_only'))
    # A physical signature is authoritative only as a bijection over the WHOLE
    # actual stateless population. A partial match never promotes UNKNOWN.
    from .template_physical_identity import is_physical_definition
    physical_rows = [r for r in rows if r.kind == 'entity' and r.registry_id is None]
    if physical_rows:
        source = evidence.template_sources
        expected = {(d.domain.removeprefix('template.'), d.native_key)
                    for d in source.ledger.definitions
                    if d.domain in ('template.sensor', 'template.binary_sensor')} if source else set()
        expected_physical = {(d.domain.removeprefix('template.'), d.native_key)
                             for d in source.ledger.definitions if is_physical_definition(d)} if source else set()
        entities = [r for r in rows if r.kind == 'entity']
        complete = (bool(expected) and len(entities) == len(expected)
            and {(r.platform, r.key) for r in entities} == expected
            and all(r.consumer_verified for r in entities)
            and not any(r.kind in ('registry', 'entry', 'coordinator') for r in rows)
            and all((r.platform, r.key) in expected_physical for r in physical_rows))
        if not complete:
            rows = [replace(r, source_verified=False, reason='yaml_physical_population_unverified')
                    if r in physical_rows else r for r in rows]
    return tuple(rows), tuple(tokens)


async def async_observe_template_consumers(hass, receipt, evidence, *, guard):
    """Two native samples fenced by the SAME ORIGINAL receipt/manager sources.

    Read-only evidence, never a persistent witness/grant or apply readiness.
    Permission/fence/code loss refuses; unsupported consumer rows remain visible.
    """
    from .yaml_source_binding import OriginalSourceEvidence
    from .native_discovery_inputs import (async_observe_discovery_inputs,
                                          assert_discovery_managers_current)
    from .yaml_validation import _settled_executor, assert_validation_current
    _need(type(evidence) is OriginalSourceEvidence, 'original_source_evidence_required')
    def check():
        value = guard()
        if inspect.isawaitable(value):
            if inspect.iscoroutine(value):
                value.close()
            _need(False, 'synchronous_guard_required')
        _need(value is None or value is True, 'guard_rejected')
        evidence.assert_receipt(receipt)
    check()
    native = _Native(hass)
    _need(receipt.version == native.version, 'native_version_changed')
    await _settled_executor(hass, native.sources)
    check()
    observed = await async_observe_discovery_inputs(hass, guard=check)
    files = {row[0]: row[1:] for row in receipt.source_files}
    for row in observed.files:
        _need(files.get('.storage/' + row.key) ==
              (hashlib.sha256(row.raw).hexdigest(), *row.identity[:2]),
              'original_native_sources_changed')
    await _settled_executor(hass, assert_validation_current, receipt)
    check()
    native.bindings()
    first = _sample(native, evidence, observed)
    await asyncio.sleep(0)
    check()
    def final_sources():
        native.sources()
        # ORIGINAL physical sources close every preceding executor await.
        # The event-loop suffix compares guards/managers/bindings synchronously.
        assert_validation_current(receipt)
    await _settled_executor(hass, final_sources)
    check()
    assert_discovery_managers_current(hass, observed, guard=check)
    native.bindings()
    second = _sample(native, evidence, observed)
    _need(first == second, 'native_consumer_observation_changed')
    return TemplateConsumers(native.version, evidence.sha256, *second)
