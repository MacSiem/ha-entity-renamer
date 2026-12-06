"""Attribute-conditional configured-dict duration under the controlled reload contract."""
import unittest

import test_native_automation_duration_prefix_root as literal
import test_native_template_mixed_yaml_server as mixed


@unittest.skipUnless(mixed.server.activation.fixture.fixtures.HAS_HA, 'actual pinned HA required')
class NativeAutomationStructuredPartialWriteFaultRootTests(unittest.IsolatedAsyncioTestCase):
    with_yaml = True
    asyncSetUp = literal.NativeAutomationDurationPrefixRootTests.asyncSetUp
    _before_start = literal.NativeAutomationDurationPrefixRootTests._before_start
    _flush_documents = literal.NativeAutomationDurationPrefixRootTests._flush_documents
    prepare = literal.NativeAutomationDurationPrefixRootTests.prepare
    emit = literal.NativeAutomationDurationPrefixRootTests.emit
    _runtime = literal.NativeAutomationDurationPrefixRootTests._runtime
    module = literal.NativeAutomationDurationPrefixRootTests.module
    stimulus = literal.NativeAutomationDurationPrefixRootTests.stimulus
    data = literal.NativeAutomationDurationPrefixRootTests.data
    _controlled_reload_refusal_case = literal.NativeAutomationDurationPrefixRootTests._controlled_reload_refusal_case

    async def _capability(self):
        native = await self.f.hass.async_add_executor_job(
            self.module('native_automation_state_binding')._Native, self.f.hass)
        return await self.f.hass.async_add_executor_job(
            self.module('native_automation_duration_binding').NativeAutomationDurationCapability,
            self.f.hass, native, True, True)

    # The former cases proved the retired selective AutomationTemplateState duration route:
    # exact restore after its own partial configured-dict writes. Since 7b0b365 new plans
    # take ControlledReloadComposition; this duration shape is refused before any effect and
    # the genuine native pending timer stays untouched (see
    # test_native_automation_duration_prefix_root._controlled_reload_refusal_case).
    async def test_attribute_conditional_dict_without_pending_controlled_reload_refuses_before_effect(self):
        await self._controlled_reload_refusal_case(
            for_yaml='    for:\n      seconds: "{{ 5 if trigger.to_state.attributes.quick else 23 + states(\'<OLD>\')|int }}"\n      milliseconds: 0\n',
            pending=False, seconds=40)
