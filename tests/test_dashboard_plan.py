"""Run after owner integrates modules into custom_components package."""
import unittest

from custom_components.ha_entity_renamer.dashboard_plan import plan_dashboard
from custom_components.ha_entity_renamer.reference_planner import PlanError


class DashboardPlanTests(unittest.TestCase):
    mapping = {'sensor.old': 'sensor.new', 'camera.old': 'camera.new'}

    def plan(self, cards):
        return plan_dashboard({'views': [{'cards': cards}]}, self.mapping)

    def test_nested_native_only_references(self):
        source = {'views': [{'title': 'sensor.old', 'sections': [{'type': 'grid',
                  'cards': [{'type': 'vertical-stack', 'cards': [
                      {'type': 'entities', 'title': 'sensor.old', 'entities': [
                          'sensor.old', {'entity': 'sensor.old', 'name': 'sensor.old'}]},
                      {'type': 'picture-entity', 'entity': 'sensor.old',
                       'camera_image': 'camera.old', 'name': 'sensor.old',
                       'image': '/local/sensor.old.png'}]}]}]}]}
        result = plan_dashboard(source, self.mapping)
        self.assertFalse(result.markers)
        self.assertEqual(4, len(result.changes))
        self.assertEqual('sensor.old', source['views'][0]['title'])
        nested = result.value['views'][0]['sections'][0]['cards'][0]['cards']
        self.assertEqual('sensor.new', nested[0]['entities'][0])
        self.assertEqual('sensor.old', nested[0]['entities'][1]['name'])
        self.assertEqual('/local/sensor.old.png', nested[1]['image'])

    def test_renamer_presentation_config_has_no_entity_dependencies(self):
        card = {'type': 'custom:ha-entity-renamer', 'title': 'sensor.old',
                'show_help': False, 'show_support': False, 'language': 'pl',
                'default_tab': 'automatic', 'tabs': ['devices', 'automatic', 'queue'],
                'grid_options': {'columns': 6, 'rows': 'auto'}}
        result = self.plan([card])
        self.assertFalse(result.markers)
        self.assertFalse(result.changes)
        self.assertEqual(result.value['views'][0]['cards'][0], card)

    def test_renamer_visibility_retains_native_reference_semantics(self):
        result = self.plan([{'type': 'custom:ha-entity-renamer',
            'visibility': [{'condition': 'state', 'entity': 'sensor.old', 'state': 'on'}]}])
        self.assertFalse(result.markers)
        self.assertEqual(len(result.changes), 1)
        self.assertEqual(result.value['views'][0]['cards'][0]['visibility'][0]['entity'], 'sensor.new')

    def test_renamer_unknown_active_field_requires_review(self):
        result = self.plan([{'type': 'custom:ha-entity-renamer', 'unknown': 'sensor.old'}])
        self.assertEqual(result.markers[0].code, 'ambiguous_dashboard_reference')
        self.assertFalse(result.changes)

    def test_statistics_external_ids_preserved(self):
        result = self.plan([{'type': 'statistics-graph', 'entities': [
            'sensor.old', 'provider:external', {'entity': 'sensor.old', 'name': 'sensor.old'}]}])
        self.assertFalse(result.markers)
        self.assertEqual(2, len(result.changes))
        self.assertEqual('provider:external', result.value['views'][0]['cards'][0]['entities'][1])

    def test_target_service_data_and_descriptions(self):
        result = self.plan([{'type': 'button', 'entity': 'sensor.old',
            'description': 'sensor.old', 'tap_action': {'action': 'perform-action',
            'perform_action': 'homeassistant.update_entity',
            'target': {'entity_id': ['sensor.old'], 'label_id': ['sensor.old']},
            'data': {'entity_id': 'sensor.old'}}}])
        self.assertFalse(result.markers)
        self.assertEqual(3, len(result.changes))
        target = result.value['views'][0]['cards'][0]['tap_action']['target']
        self.assertEqual(['sensor.old'], target['label_id'])

    def test_recursive_conditions_and_reference_comparisons(self):
        result = self.plan([{'type': 'conditional', 'conditions': [{'condition': 'and',
            'conditions': [{'condition': 'numeric_state', 'entity': 'sensor.old',
                            'above': 'sensor.old'},
                           {'entity': 'sensor.old', 'state': ['off', 'sensor.old']}]}],
            'card': {'type': 'entity', 'entity': 'sensor.old'}}])
        self.assertFalse(result.markers)
        self.assertEqual(5, len(result.changes))

    def test_custom_card_reference_changes_and_dynamic_lookup_blocks(self):
        result = self.plan([{'type': 'custom:template-card', 'entity': 'sensor.old',
                             'template': "states['sensor.' + name]"}])
        self.assertEqual(len(result.changes), 1)
        self.assertIn('dynamic_dashboard_reference', {marker.code for marker in result.markers})

    def test_unknown_type_alone_is_not_a_blocker(self):
        for card in [{'type': 'new-native-card', 'entities': []},
                     {'type': 'entity', 'entity': 'sensor.old', 'unknown': 7}]:
            with self.subTest(card=card):
                self.assertFalse(self.plan([card]).markers)
        self.assertTrue(self.plan([{'type': 'button', 'entity': '{{ prefix ~ name }}'}]).markers)

    def test_markdown_static_jinja_only(self):
        result = self.plan([{'type': 'markdown', 'entity_ids': ['sensor.old'],
            'content': "label sensor.old {{ states('sensor.old') }}"}])
        self.assertFalse(result.markers)
        self.assertEqual(2, len(result.changes))
        self.assertIn('label sensor.old', result.value['views'][0]['cards'][0]['content'])

    def test_urls_labels_and_empty_dashboard(self):
        result = self.plan([{'type': 'button', 'name': 'sensor.old',
            'tap_action': {'action': 'url', 'url_path': 'https://example.invalid/sensor.old'}}])
        self.assertFalse(result.changes)
        self.assertFalse(result.markers)
        self.assertFalse(plan_dashboard({'views': []}, self.mapping).markers)

    def test_cycles_rejected_before_schema_walk(self):
        value = {}; value['views'] = [value]
        with self.assertRaises(PlanError): plan_dashboard(value, self.mapping)

    def test_strategy_is_coverage_blocker_but_unknown_feature_is_traversed(self):
        self.assertTrue(plan_dashboard({'strategy': {'type': 'custom:dynamic'}}, self.mapping).markers)

    def test_builtin_registry_strategy_without_options_needs_no_change(self):
        for kind in ('map', 'original-states', 'areas', 'home'):
            result = plan_dashboard({'strategy': {'type': kind}}, self.mapping)
            self.assertFalse(result.markers, kind); self.assertFalse(result.changes, kind)
        view = plan_dashboard({'views': [{'strategy': {'type': 'map'}}]}, self.mapping)
        self.assertFalse(view.markers)
        for strategy in ({'type': 'map', 'hidden_entities': ['sensor.old']}, {'type': 'original-states', 'areas': {}},
                         {'type': 'iframe'}, {'type': 'custom:map'}, {'type': 'MAP'}):
            self.assertTrue(plan_dashboard({'strategy': strategy}, self.mapping).markers, strategy)
        result = self.plan([{'type': 'tile', 'entity': 'sensor.old',
                             'features': [{'type': 'custom:feature', 'entity': 'sensor.old'}]}])
        self.assertFalse(result.markers)
        self.assertEqual(len(result.changes), 2)


if __name__ == '__main__': unittest.main()
