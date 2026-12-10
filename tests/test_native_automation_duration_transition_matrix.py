"""Remaining real duration cancellation/replacement/admission transitions.

Reuse the existing full Root bodies, without rediscovering completed cases.
"""
import unittest

import test_native_automation_duration_prefix_root as duration


def load_tests(loader, tests, pattern):
    # Cancellation/replacement/admission transitions of the retired selective
    # duration route are deleted (7b0b365, ControlledReloadComposition). The
    # still-valid pre-effect refusals and the current contract remain.
    selected = (
        'test_foreign_cancel_route_is_refused_before_effect_without_cleaning_it',
        'test_native_match_all_overwrite_orphan_refuses_before_effect_and_is_preserved',
        'test_literal_duration_controlled_reload_refuses_before_effect',
    )
    return unittest.TestSuite(duration.NativeAutomationDurationPrefixRootTests(name)
                              for name in selected)
