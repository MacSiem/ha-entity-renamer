"""Pure synthetic fixtures. Owner runs via approved unit-test runner."""
import asyncio
from copy import deepcopy
from enum import StrEnum
from types import SimpleNamespace
import unittest

from custom_components.ha_entity_renamer.helper_plan import plan_helper, rebase_after_listeners
from custom_components.ha_entity_renamer.helper_native import apply_entry, inventory, read_entry, UnsupportedEntryReferences, partition_entry_coverage

MAP = {'sensor.before': 'sensor.after'}


def snapshot(domain, data=None, options=None):
    return {'domain': domain, 'identity': {'entry_id': 'synthetic', 'unique_id': 'fixed',
            'title': 'Display', 'version': 1, 'minor_version': 1, 'source': 'user', 'disabled_by': None,
            'pref_disable_new_entities': False, 'pref_disable_polling': False},
            'data': data or {}, 'options': options or {}, 'subentries': {}}


class PlannerTests(unittest.TestCase):
    def test_blocked_entry_review_contains_source_and_reference_not_private_value(self):
        plan = plan_helper(snapshot('custom_example', {'expression': 'secret states("sensor.before")'}), MAP)
        self.assertTrue(plan.blocked)
        error = UnsupportedEntryReferences((plan,), MAP)
        self.assertEqual(error.sources[0]['domain'], 'custom_example')
        self.assertEqual(error.sources[0]['entry_id'], 'synthetic')
        self.assertEqual(error.sources[0]['references'], ['sensor.before'])
        self.assertNotIn('secret', repr(error.sources))

    def test_unrelated_dynamic_entry_is_reported_without_claiming_affected_reference(self):
        affected = plan_helper(snapshot('custom_example', {'source': 'sensor.before'}), MAP)
        uncertain = plan_helper(snapshot('other_custom', {'expression': '{{ states(variable) }}'}), MAP)
        clean = plan_helper(snapshot('unrelated', {'name': 'a normal value'}), MAP)
        blocked, limitations = partition_entry_coverage((affected, uncertain, clean), MAP)
        self.assertEqual([row['domain'] for row in blocked], ['custom_example'])
        self.assertEqual(blocked[0]['references'], ['sensor.before'])
        self.assertEqual([row['domain'] for row in limitations], ['other_custom'])
        self.assertEqual(limitations[0]['references'], [])

    def test_unrelated_template_entry_is_proven_before_ordinary_route(self):
        from custom_components.ha_entity_renamer.helper_native import template_entries_require_lifecycle
        def plan(options):
            return plan_helper(snapshot('template', options={'name': 'Constant', **options}), MAP)
        constant = plan({'template_type': 'sensor', 'state': '{{ 1 }}'})
        dependent = plan({'template_type': 'sensor', 'state': "{{ states('sensor.before') }}"})
        dynamic = plan({'template_type': 'sensor', 'state': "{{ states('sensor.' ~ suffix) }}"})
        unknown = plan({'template_type': 'sensor', 'turn_on': [{'target': {'entity_id': 'sensor.before'}}]})
        self.assertFalse(template_entries_require_lifecycle((constant,)))
        for item in (dependent, dynamic, unknown):
            self.assertTrue(template_entries_require_lifecycle((item,)))
        self.assertTrue(template_entries_require_lifecycle((constant, dependent)))

    def test_constant_entry_census_receives_accepted_config_entries(self):
        # E6 native r3: a constant helper beside a YAML template reached the
        # runtime census without core.config_entries (KeyError, plain Review
        # unavailable). Every census projection must carry the entries.
        import ast
        from pathlib import Path
        root = Path(__file__).resolve().parents[1] / 'custom_components' / 'ha_entity_renamer'
        calls = []
        for path in sorted(root.glob('*.py')):
            for node in ast.walk(ast.parse(path.read_text())):
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                        and node.func.attr == 'accepted_runtime_documents'):
                    keywords = {k.arg: k.value for k in node.keywords}
                    value = keywords.get('include_entries')
                    calls.append((path.name, node.lineno,
                                  isinstance(value, ast.Constant) and value.value is True))
        self.assertGreaterEqual(len(calls), 4)
        self.assertEqual([c for c in calls if not c[2]], [])

    def test_constant_entry_without_accepted_entries_is_named_refusal(self):
        from custom_components.ha_entity_renamer.native_template_state_binding import _constant_entry_token
        platform = SimpleNamespace(config_entry=SimpleNamespace(entry_id='synthetic'))
        documents = {'core.entity_registry': {'data': {'entities': []}}}
        with self.assertRaisesRegex(ValueError, '^template_constant_entry_missing$'):
            _constant_entry_token(None, None, None, documents, platform, 'sensor.constant',
                                  None, {}, None)

    def test_post_effect_history_refusal_reports_committed_state(self):
        # E6 native r3 (2025.6.0 dependent): the forward effect was committed
        # (registry renamed, journal applied/verified) but the final history
        # fence refused, so apply replied apply_refused. After the effect the
        # reply must keep the committed status with a typed warning.
        from custom_components.ha_entity_renamer.post_effect_outcome import (
            POST_EFFECT_HISTORY_UNVERIFIED, post_effect_history)
        from custom_components.ha_entity_renamer.transaction import Plan, Record, Refused
        record = Record('op', Plan('p', (), (), (), '', ()), status='applied', phases=())

        class Session:
            def __init__(self, error=None):
                self.error, self.seen = error, []
            async def _final_loaded_history(self, snapshot):
                self.seen.append(snapshot)
                if self.error is not None:
                    raise self.error

        clean = Session()
        self.assertIs(asyncio.run(post_effect_history(clean, 'after', record)), record)
        self.assertEqual(clean.seen, ['after'])
        refused = asyncio.run(post_effect_history(
            Session(Refused('template_reverse_history_identity_changed')), 'after', record))
        self.assertEqual((refused.status, refused.reason, refused.operation_id),
                         ('applied', POST_EFFECT_HISTORY_UNVERIFIED, 'op'))
        rolled = asyncio.run(post_effect_history(
            Session(Refused('x')), 'before', Record('op', record.plan, status='rolled_back')))
        self.assertEqual(rolled.status, 'rolled_back')
        with self.assertRaises(RuntimeError):  # Non-refusal failures still propagate.
            asyncio.run(post_effect_history(Session(RuntimeError('io')), 'after', record))

    def test_post_effect_fences_use_committed_outcome_and_pre_effect_fences_refuse(self):
        import ast
        from pathlib import Path
        root = Path(__file__).resolve().parents[1] / 'custom_components' / 'ha_entity_renamer'
        for name, method, post, pre in (('native_template_forward.py', 'apply', 'after', 'before'),
                                        ('native_template_reverse.py', 'rollback', 'before', 'after')):
            tree = ast.parse((root / name).read_text())
            apply = next(n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef)
                         and n.name == method)
            direct, wrapped = [], []
            for node in ast.walk(apply):
                if not isinstance(node, ast.Call):
                    continue
                if isinstance(node.func, ast.Attribute) and node.func.attr == '_final_loaded_history':
                    direct.append(getattr(node.args[0], 'attr', None))
                elif isinstance(node.func, ast.Name) and node.func.id == 'post_effect_history':
                    wrapped.append(getattr(node.args[1], 'attr', None))
            with self.subTest(module=name):
                self.assertEqual(wrapped, [post])
                self.assertIn(pre, direct)
                self.assertNotIn(post, direct)

    def test_native_schemas_and_identity(self):
        for domain, field, value in [('group', 'entities', ['sensor.before']),
            ('min_max', 'entity_ids', ['sensor.before']), ('integration', 'source', 'sensor.before'),
            ('utility_meter', 'source', 'sensor.before'), ('derivative', 'source', 'sensor.before'),
            ('filter', 'entity_id', 'sensor.before'), ('statistics', 'entity_id', 'sensor.before'),
            ('threshold', 'entity_id', 'sensor.before')]:
            with self.subTest(domain=domain):
                before = snapshot(domain, options={field: value, 'name': 'sensor.before'})
                plan = plan_helper(before, MAP)
                self.assertFalse(plan.blocked, plan.markers)
                self.assertEqual(plan.after['identity'], before['identity'])
                self.assertEqual(plan.after['options']['name'], 'sensor.before')
                self.assertNotEqual(plan.after['options'][field], value)
                self.assertEqual(before['options'][field], value)

    def test_registry_uuid_preserved(self):
        before = snapshot('integration', options={'source': 'uuid-reference'})
        self.assertEqual(plan_helper(before, MAP).after, before)

    def test_native_listener_forms_and_foreign_edits(self):
        plan = plan_helper(snapshot('integration', options={'source': 'sensor.before'}), MAP)
        self.assertEqual(rebase_after_listeners(plan, plan.before), plan.after)
        self.assertEqual(rebase_after_listeners(plan, plan.after), plan.after)
        changed = deepcopy(plan.after)
        changed['identity']['title'] = 'foreign'
        with self.assertRaisesRegex(ValueError, 'conflict'):
            rebase_after_listeners(plan, changed)

    def test_powercalc_listener_does_not_hide_other_edits(self):
        plan = plan_helper(snapshot('powercalc', {'entity_id': 'sensor.before',
            'energy_price_sensor': 'sensor.before', 'group_power_entities': ['sensor.before'],
            'cost': {'energy_sensor_id': 'sensor.before'}}), MAP)
        self.assertFalse(plan.blocked)
        native = deepcopy(plan.before)
        native['data']['entity_id'] = 'sensor.after'
        self.assertEqual(rebase_after_listeners(plan, native), plan.after)
        native['data']['energy_price_sensor'] = 'sensor.after'
        with self.assertRaisesRegex(ValueError, 'conflict'):
            rebase_after_listeners(plan, native)

    def test_template_and_dynamic_blocker(self):
        plan = plan_helper(snapshot('template', options={
            'state': "{{ states('sensor.before') }}",
            'additional_options': {'availability': "{{ is_state('sensor.before', 'on') }}"}}), MAP)
        self.assertFalse(plan.blocked, plan.markers)
        self.assertIn('sensor.after', plan.after['options']['state'])
        self.assertTrue(plan_helper(snapshot('template', options={
            'state': "{{ states('sensor.' ~ suffix) }}"}), MAP).blocked)

    def test_unknown_domain_nested_action_and_subentry_block(self):
        for before in [snapshot('unknown', {'source': 'sensor.before'}),
            snapshot('unknown', {'expression': '{{ states(variable) }}'}),
            snapshot('template', options={'turn_on': [{'target': {'entity_id': 'sensor.before'}}]}),
            snapshot('powercalc', {'fixed': {'power': "{{ states('sensor.before') }}"}})]:
            self.assertTrue(plan_helper(before, MAP).blocked)
        before = snapshot('group')
        before['subentries'] = {'s': {'data': {'entities': ['sensor.before']}}}
        self.assertTrue(plan_helper(before, MAP).blocked)

    def test_unknown_domain_unaffected_is_not_claimed_complete(self):
        plan = plan_helper(snapshot('unknown', {'enabled': True}), MAP)
        self.assertFalse(plan.blocked)
        self.assertEqual(plan.coverage, 'installed_schema_fields_only')

    def test_dynamic_scalar_blocks_even_without_literal_source(self):
        self.assertTrue(plan_helper(snapshot('integration', options={'source': '{{ states(variable) }}'}), MAP).blocked)

    def test_wrong_reference_type_and_data_layout_block(self):
        self.assertTrue(plan_helper(snapshot('group', options={'entities': {'bad': 'sensor.before'}}), MAP).blocked)
        self.assertTrue(plan_helper(snapshot('integration', {'source': 'sensor.before'}), MAP).blocked)


class NativeTests(unittest.IsolatedAsyncioTestCase):
    def setup_bridge(self, before):
        entry = SimpleNamespace(domain=before['domain'], **before['identity'],
            data=deepcopy(before['data']), options=deepcopy(before['options']), subentries={}, state=SimpleNamespace(value='loaded'))
        self.calls = []
        def update(e, **kwargs):
            self.calls.append('write')
            e.data, e.options = deepcopy(kwargs['data']), deepcopy(kwargs['options'])
            return True
        async def reload(_):
            self.calls.append('reload')
            return True
        manager = SimpleNamespace(async_get_entry=lambda _: entry,
                                  async_entries=lambda: (entry,),
                                  async_update_entry=update, async_reload=reload)
        hass = SimpleNamespace(config_entries=manager)
        async def settle(): self.calls.append('settle')
        async def intent(before, after): self.calls.append('intent')
        async def runtime(after): self.calls.append('runtime')
        async def validate(after): pass
        return hass, entry, dict(validate_snapshot=validate, guard=lambda: None, settle=settle,
                                record_intent=intent, verify_runtime=runtime)

    def test_inventory_accepts_powercalc_ui_strenum_keys_and_values(self):
        class CalculationStrategy(StrEnum):
            FIXED = 'fixed'

        class SensorType(StrEnum):
            VIRTUAL_POWER = 'virtual_power'

        before = snapshot('powercalc', {
            'entity_id': 'sensor.before',
            'mode': 'fixed',
            'sensor_type': SensorType.VIRTUAL_POWER,
            CalculationStrategy.FIXED: {'power': 10},
        })
        hass, entry, _ = self.setup_bridge(before)
        plan, = inventory(hass, MAP)
        data = plan.before['data']
        self.assertIs(type(data['sensor_type']), str)
        self.assertTrue(all(type(key) is str for key in data))
        self.assertEqual(data['fixed'], {'power': 10})
        self.assertEqual(plan.after['data']['entity_id'], 'sensor.after')
        self.assertEqual(plan.listener_paths, (('data', 'entity_id'),))
        self.assertTrue(any(key is CalculationStrategy.FIXED for key in entry.data))
        self.assertIs(entry.data['sensor_type'], SensorType.VIRTUAL_POWER)
        blocked, limitations = partition_entry_coverage((plan,), MAP)
        self.assertEqual(blocked[0]['domain'], 'powercalc')
        self.assertEqual(blocked[0]['references'], ['sensor.before'])
        self.assertFalse(limitations)

    def test_inventory_normalizes_template_platform_without_mutating_entry(self):
        class Platform(StrEnum):
            SENSOR = 'sensor'

        before = snapshot('template', options={
            'template_type': Platform.SENSOR, 'name': 'helper'})
        hass, entry, _ = self.setup_bridge(before)
        plan, = inventory(hass, MAP)
        self.assertIs(type(plan.before['options']['template_type']), str)
        self.assertEqual(plan.before['options']['template_type'], 'sensor')
        self.assertFalse(plan.blocked)
        self.assertIs(entry.options['template_type'], Platform.SENSOR)

    def test_template_unknown_value_remains_fail_closed(self):
        before = snapshot('template', options={'template_type': object()})
        hass, _, _ = self.setup_bridge(before)
        with self.assertRaisesRegex(ValueError, 'unsupported value type'):
            inventory(hass, MAP)

    async def test_reload_and_readback(self):
        before = snapshot('group', options={'entities': ['sensor.before']})
        hass, _, callbacks = self.setup_bridge(before)
        result = await apply_entry(hass, plan_helper(before, MAP), **callbacks)
        self.assertEqual(self.calls, ['settle', 'intent', 'write', 'reload', 'settle', 'runtime'])
        self.assertEqual(result['persistence'], 'unknown')

    async def test_listener_only_no_duplicate_reload(self):
        before = snapshot('powercalc', {'entity_id': 'sensor.before'})
        plan = plan_helper(before, MAP)
        hass, entry, callbacks = self.setup_bridge(before)
        entry.data = deepcopy(plan.after['data'])
        result = await apply_entry(hass, plan, **callbacks)
        self.assertFalse(result['adapter_write'])
        self.assertNotIn('write', self.calls)
        self.assertNotIn('reload', self.calls)

    async def test_edit_during_journal_await_rejected(self):
        before = snapshot('group', options={'entities': ['sensor.before']})
        hass, entry, callbacks = self.setup_bridge(before)
        async def edit(_, after): entry.title = 'foreign'
        callbacks['record_intent'] = edit
        with self.assertRaisesRegex(ValueError, 'conflict'):
            await apply_entry(hass, plan_helper(before, MAP), **callbacks)
        self.assertNotIn('write', self.calls)

    async def test_inactive_entry_is_updated_without_loading(self):
        before = snapshot('group', options={'entities': ['sensor.before']})
        hass, entry, callbacks = self.setup_bridge(before)
        entry.state.value = 'not_loaded'
        result = await apply_entry(hass, plan_helper(before, MAP), **callbacks)
        self.assertTrue(result['adapter_write'])
        self.assertNotIn('reload', self.calls)
        self.assertEqual(entry.state.value, 'not_loaded')
        self.assertEqual(entry.options['entities'], ['sensor.after'])

    async def test_failed_reload_does_not_report_success(self):
        before = snapshot('group', options={'entities': ['sensor.before']})
        hass, entry, callbacks = self.setup_bridge(before)
        async def fail(_): return False
        hass.config_entries.async_reload = fail
        with self.assertRaisesRegex(ValueError, 'reload_failed'):
            await apply_entry(hass, plan_helper(before, MAP), **callbacks)


if __name__ == '__main__':
    unittest.main()
