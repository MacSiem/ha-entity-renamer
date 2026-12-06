"""Configured duration with a trigger-only dependency under the controlled reload contract."""
import unittest

import test_native_automation_duration_prefix_root as literal
import test_native_template_mixed_yaml_server as mixed


@unittest.skipUnless(mixed.server.activation.fixture.fixtures.HAS_HA, 'actual pinned HA required')
class NativeAutomationConfiguredDurationReviewReproRootTests(unittest.IsolatedAsyncioTestCase):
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
            self.f.hass, native, True)

    # The former cases proved the retired selective AutomationTemplateState duration route:
    # second-edge configured-duration fault restore of the selective Root. Since 7b0b365 new
    # plans take ControlledReloadComposition; this duration shape is refused before any
    # effect and the genuine native pending timer stays untouched (see
    # test_native_automation_duration_prefix_root._controlled_reload_refusal_case).
    async def test_trigger_conditional_scalar_pending_controlled_reload_refuses_and_native_timer_expires_once(self):
        await self._controlled_reload_refusal_case(
            for_yaml='    for: "{{ 40 if trigger.to_state.state == \'17\' else 41 }}"\n',
            pending=True, seconds=40)
