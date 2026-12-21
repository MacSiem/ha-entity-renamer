"""Controlled reload refuses before effect when a live trigger would observe the rename.

A controlled reload renames registry rows while every automation still runs its
ORIGINAL program. HA re-adds the renamed entity: the old ID sees new_state None
and the new ID sees old_state None, so a state trigger without ``to`` runs its
action. Only the idle quiesce lifecycle detaches such triggers first. Every
other controlled plan must refuse in Review, Apply and ordinary reverse, before
the operation record and every native effect.
"""
from core_versions import CORE_12
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import re
import unittest

from homeassistant.helpers.entity_component import DATA_INSTANCES

from custom_components.ha_entity_renamer import native_template_yaml_server as server
from custom_components.ha_entity_renamer.native_template_state_composition import (
    ControlledReloadComposition, MixedTemplateStateComposition)
from custom_components.ha_entity_renamer.transaction import Refused

COMPONENT = Path(server.__file__).resolve().parent


def automation(entity_id, *triggers, enabled=True):
    return SimpleNamespace(entity_id=entity_id, _is_enabled=enabled,
                           _async_detach_triggers=(lambda: None) if enabled else None,
                           _trigger_config=list(triggers))


def hass(*entities):
    component = SimpleNamespace(entities=list(entities))
    return SimpleNamespace(data={DATA_INSTANCES: {'automation': component}},
                           config=SimpleNamespace(components=set()))


class Template:
    def __init__(self, template):
        self.template = template


def session(native, composition, mapping, *, platform='sensor'):
    changes = tuple(SimpleNamespace(kind='entity', identity='uuid-' + old, mapping={old: new},
                                    before={'platform': platform, 'entity_id': old})
                    for old, new in mapping.items())
    return SimpleNamespace(hass=native, composition=composition, registry_changes=changes,
                           mapping=dict(mapping),
                           receipt=SimpleNamespace(changed_domains=('automation',)))


class ControlledTriggerExposure(unittest.TestCase):
    def exposure(self, *entities, removed=('sensor.source',), added=('sensor.next',)):
        return server.controlled_trigger_exposure(hass(*entities), removed, added)

    def test_state_trigger_without_to_observes_removal(self):
        row = automation('automation.a', {'platform': 'state', 'entity_id': ['sensor.source']})
        self.assertEqual(self.exposure(row), ('automation.a',))
        row = automation('automation.a', {'platform': 'state', 'entity_id': ['sensor.source'], 'to': None})
        self.assertEqual(self.exposure(row), ('automation.a',))

    def test_explicit_to_never_matches_removal(self):
        row = automation('automation.a', {'platform': 'state', 'entity_id': ['sensor.source'], 'to': 'on'})
        self.assertEqual(self.exposure(row), ())

    def test_any_state_trigger_on_the_added_id_is_exposed(self):
        row = automation('automation.a', {'platform': 'state', 'entity_id': ['sensor.next'], 'to': 'on'})
        self.assertEqual(self.exposure(row), ('automation.a',))

    def test_other_trigger_platforms_naming_an_id_are_exposed(self):
        row = automation('automation.a', {'platform': 'template',
                                          'value_template': Template("{{ is_state('sensor.source', 'on') }}")})
        self.assertEqual(self.exposure(row), ('automation.a',))
        row = automation('automation.b', {'platform': 'device', 'entity_id': 'uuid-sensor.source'})
        self.assertEqual(self.exposure(row, removed=('sensor.source', 'uuid-sensor.source')), ('automation.b',))

    def test_unrelated_prefix_disabled_and_event_triggers_are_not_exposed(self):
        rows = (automation('automation.prefix', {'platform': 'state', 'entity_id': ['sensor.source_two']}),
                automation('automation.template', {'platform': 'template',
                                                   'value_template': Template("{{ states('sensor.source_two') }}")}),
                automation('automation.off', {'platform': 'state', 'entity_id': ['sensor.source']}, enabled=False),
                automation('automation.event', {'platform': 'event', 'event_type': ['renamer_probe']}))
        self.assertEqual(self.exposure(*rows), ())

    def test_no_automation_component(self):
        native = SimpleNamespace(data={}, config=SimpleNamespace(components=set()))
        self.assertEqual(server.controlled_trigger_exposure(native, {'sensor.source'}, ()), ())


class ControlledTriggerScope(unittest.TestCase):
    def setUp(self):
        self.controlled = object.__new__(ControlledReloadComposition)
        self.observer = automation('automation.observer',
                                   {'platform': 'state', 'entity_id': ['sensor.source']})

    def test_exposed_controlled_plan_refuses_with_typed_reason(self):
        value = session(hass(self.observer), self.controlled,
                        {'sensor.source': 'sensor.next', 'automation.own': 'automation.own_next'})
        with self.assertRaisesRegex(Refused, r'\Acontrolled_automation_trigger_unsupported\Z'):
            server.assert_controlled_trigger_scope(value, 'forward', idle=False)

    def test_idle_lifecycle_and_uncontrolled_routes_are_not_gated(self):
        value = session(hass(self.observer), self.controlled, {'sensor.source': 'sensor.next'})
        server.assert_controlled_trigger_scope(value, 'forward', idle=True)
        value = session(hass(self.observer), object.__new__(MixedTemplateStateComposition),
                        {'sensor.source': 'sensor.next'})
        server.assert_controlled_trigger_scope(value, 'forward', idle=False)

    def test_moving_script_rows_are_left_to_the_script_cutover(self):
        from custom_components.ha_entity_renamer.controlled_script_composition import ControlledScriptComposition
        script = object.__new__(ControlledScriptComposition)
        observer = automation('automation.observer', {'platform': 'state', 'entity_id': ['script.own']})
        value = session(hass(observer), script, {'script.own': 'script.own_next'}, platform='script')
        server.assert_controlled_trigger_scope(value, 'forward', idle=False)
        value = session(hass(self.observer), script, {'sensor.source': 'sensor.next'})
        with self.assertRaisesRegex(Refused, 'controlled_automation_trigger_unsupported'):
            server.assert_controlled_trigger_scope(value, 'forward', idle=False)
        # Without the cutover the same Script row is gated.
        value = session(hass(observer), self.controlled, {'script.own': 'script.own_next'}, platform='script')
        with self.assertRaisesRegex(Refused, 'controlled_automation_trigger_unsupported'):
            server.assert_controlled_trigger_scope(value, 'forward', idle=False)

    def test_reverse_observes_the_new_ids(self):
        after = automation('automation.observer', {'platform': 'state', 'entity_id': ['sensor.next']})
        value = session(hass(after), self.controlled, {'sensor.source': 'sensor.next'})
        with self.assertRaisesRegex(Refused, 'controlled_automation_trigger_unsupported'):
            server.assert_controlled_trigger_scope(value, 'rollback', idle=False)
        unrelated = automation('automation.observer', {'platform': 'state', 'entity_id': ['sensor.other']})
        server.assert_controlled_trigger_scope(
            session(hass(unrelated), self.controlled, {'sensor.source': 'sensor.next'}), 'rollback', idle=False)

    def test_reverse_restored_program_sees_the_original_ids_added(self):
        # Reverse puts the original program back before the original IDs are
        # re-added (old_state None): `to:` alone does not keep it from running.
        after_to = automation('automation.observer',
                              {'platform': 'state', 'entity_id': ['sensor.next'], 'to': ['13']})
        value = session(hass(after_to), self.controlled, {'sensor.source': 'sensor.next'})
        with self.assertRaisesRegex(Refused, r'\Acontrolled_automation_trigger_unsupported\Z'):
            server.assert_controlled_trigger_scope(value, 'rollback', idle=False)
        guarded = automation('automation.observer', {'platform': 'state', 'entity_id': ['sensor.next'],
                                                    'from': ['5'], 'to': ['13']})
        value = session(hass(guarded), self.controlled, {'sensor.source': 'sensor.next'})
        server.assert_controlled_trigger_scope(value, 'rollback', idle=False)
        self.assertEqual(server.controlled_trigger_exposure(hass(guarded), ('sensor.next',), ('sensor.source',),
                                                            restores_program=True), ())
        self.assertEqual(server.controlled_trigger_exposure(hass(after_to), ('sensor.next',), ('sensor.source',),
                                                            restores_program=True), ('automation.observer',))

    def test_idle_lifecycle_stays_exact_to_core_2026_11_1_and_12(self):
        # Only 11.1 and the Core 2026.12 profiles qualify the idle quiesce
        # lifecycle; on the other Cores an observed plain rename is refused.
        composition = object.__new__(ControlledReloadComposition)
        profile = 'custom_components.ha_entity_renamer.core_profile.__version__'
        observed = session(hass(self.observer), composition, {'sensor.source': 'sensor.next'})
        for version in ('2025.6.0', '2026.10.2', '2026.10.4', '2026.11.1', '2026.12.0b3', '2026.12.3'):
            with patch(profile, version):
                idle = server._plain_idle_controlled(observed)
                self.assertIs(idle, version in ('2026.11.1', '2026.11.3') + CORE_12, version)
                if not idle:
                    with self.assertRaisesRegex(Refused, 'controlled_automation_trigger_unsupported'):
                        server.assert_controlled_trigger_scope(observed, 'forward', idle=idle)
        unobserved = session(hass(), composition, {'sensor.source': 'sensor.next'})
        server.assert_controlled_trigger_scope(unobserved, 'forward', idle=False)


    def test_idle_lifecycle_refuses_selected_names_before_effect(self):
        # 2026.11.1: a name change on the idle lifecycle fails check_live after
        # the registry write, so it is refused in Review/Apply/reverse instead.
        for names in ({'entity_names': {'sensor.source': 'Renamed'}},
                      {'device_names': {'device-1': 'Renamed device'}}):
            value = session(hass(self.observer), self.controlled, {'sensor.source': 'sensor.next'})
            value.entity_names, value.device_names = {}, {}
            vars(value).update(names)
            for direction in ('forward', 'rollback'):
                with self.assertRaisesRegex(Refused, r'\Aselected_names_mixed_lifecycle_unsupported\Z'):
                    server.assert_controlled_trigger_scope(value, direction, idle=True)
        value = session(hass(self.observer), self.controlled, {'sensor.source': 'sensor.next'})
        value.entity_names, value.device_names = {}, {}
        server.assert_controlled_trigger_scope(value, 'forward', idle=True)
        # An uncontrolled route is never gated, names or not.
        value = session(hass(self.observer), object.__new__(MixedTemplateStateComposition),
                        {'sensor.source': 'sensor.next'})
        value.entity_names = {'sensor.source': 'Renamed'}
        server.assert_controlled_trigger_scope(value, 'forward', idle=True)


class GateOrdering(unittest.TestCase):
    def test_review_gate_precedes_native_inputs(self):
        source = (COMPONENT / 'native_template_state_server.py').read_text()
        gate = source.index("assert_controlled_trigger_scope(self, 'forward', idle=_plain_idle_controlled(self))")
        self.assertLess(gate, source.index('inputs = await self.preparations.create_native_inputs(own'))

    def test_apply_gate_precedes_record_and_effects(self):
        source = (COMPONENT / 'native_template_yaml_server.py').read_text()
        apply = source.index('    async def apply(self):')
        gate = source.index("assert_controlled_trigger_scope(self, 'forward', idle=idle_controlled)", apply)
        for effect in ('prepare_preserving_enabled()', 'await self.journal.create(Record(',
                       'self._coordinator().apply('):
            self.assertLess(gate, source.index(effect, apply), effect)

    def test_reverse_gate_precedes_effects_but_never_blocks_recovery(self):
        source = (COMPONENT / 'native_template_yaml_server.py').read_text()
        rollback = source.index('    async def rollback(self):')
        gate = source.index("assert_controlled_trigger_scope(self, 'rollback', idle=idle_controlled)", rollback)
        guard = source.rindex("if not prefix and not getattr(self, 'complete_unknown_recovery', False):", rollback, gate)
        self.assertLess(rollback, guard)
        self.assertLess(gate, source.index('prepare_preserving_enabled()', rollback))

    def test_websocket_maps_the_typed_reason(self):
        ws = (COMPONENT / 'websocket_api.py').read_text()
        self.assertRegex(ws, r"'controlled_automation_trigger_unsupported':\s*\n\s*\('unsupported_automation_trigger'")
        js = (COMPONENT / 'www/ha-entity-renamer.js').read_text()
        self.assertIn("'unsupported_automation_trigger'", js)
        self.assertTrue(re.search(r"refusalCode === 'unsupported_automation_trigger' \? this\._migrationText\("
                                  r"'An enabled automation is triggered by an entity", js))


if __name__ == '__main__':
    unittest.main()
