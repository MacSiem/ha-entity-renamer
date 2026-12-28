"""Retained-duration trigger variants under the current controlled reload contract.

Reuse real fixture and acceptance bodies without inheriting completed cases.
Execute through the owner's FIFO on each actual pinned Core image.
"""
import unittest

import test_native_automation_duration_prefix_root as duration


@unittest.skipUnless(duration.mixed.server.activation.fixture.fixtures.HAS_HA,
                     'actual pinned HA required')
class NativeAutomationDurationRetainedMatrixTests(unittest.IsolatedAsyncioTestCase):
    with_yaml = True
    asyncSetUp = duration.NativeAutomationDurationPrefixRootTests.asyncSetUp
    _before_start = duration.NativeAutomationDurationPrefixRootTests._before_start
    _flush_documents = duration.NativeAutomationDurationPrefixRootTests._flush_documents
    prepare = duration.NativeAutomationDurationPrefixRootTests.prepare
    emit = duration.NativeAutomationDurationPrefixRootTests.emit
    _runtime = duration.NativeAutomationDurationPrefixRootTests._runtime
    module = duration.NativeAutomationDurationPrefixRootTests.module
    stimulus = duration.NativeAutomationDurationPrefixRootTests.stimulus
    data = duration.NativeAutomationDurationPrefixRootTests.data
    _capability = duration.NativeAutomationDurationPrefixRootTests._capability
    _controlled_reload_refusal_case = duration.NativeAutomationDurationPrefixRootTests._controlled_reload_refusal_case

    # The retained-timer variants proved the retired selective duration route
    # (7b0b365). Current contract per trigger filter: ControlledReloadComposition
    # refuses before any effect and the genuine native pending timer expires once.
    async def test_neutral_pending_controlled_reload_refuses_and_native_timer_expires_once(self):
        await self._controlled_reload_refusal_case(
            for_yaml='    for: {seconds: 40}\n', pending=True, seconds=40)

    async def test_from_only_pending_controlled_reload_refuses_and_native_timer_expires_once(self):
        await self._controlled_reload_refusal_case(
            filters='    from: "16"\n', for_yaml='    for: {seconds: 40}\n', pending=True, seconds=40)

    async def test_structured_dict_pending_controlled_reload_refuses_and_native_timer_expires_once(self):
        await self._controlled_reload_refusal_case(
            for_yaml='    for:\n      seconds: 40\n      milliseconds: 0\n', pending=True, seconds=40)
