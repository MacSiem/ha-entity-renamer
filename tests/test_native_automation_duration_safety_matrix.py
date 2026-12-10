"""Exact affected native safety cohort; no inherited or completed matrices.

All bodies use actual Core fixtures, native effects and original readbacks.
The owner runs this cohort through FIFO on minimum and current Core.
"""
import unittest

import test_native_automation_duration_prefix_root as duration


def load_tests(loader, tests, pattern):
    # The partial-write, active-expiry and context-drift cases protected the
    # retired selective duration transport, and the two ordinary Root cases of
    # test_native_automation_prefix_root assert the retired AutomationTemplate
    # State composition; all are unreachable since 7b0b365 (ControlledReload
    # Composition). The affected safety cohort is now the pre-effect refusal.
    selected = (
        'test_literal_pending_duration_controlled_reload_refuses_and_native_timer_expires_once',
        'test_foreign_cancel_route_is_refused_before_effect_without_cleaning_it',
        'test_native_match_all_overwrite_orphan_refuses_before_effect_and_is_preserved',
    )
    return unittest.TestSuite(duration.NativeAutomationDurationPrefixRootTests(name)
                              for name in selected)
