"""Scalar render/CV-error and computed-zero duration shapes (controlled reload contract)."""
import unittest
import test_native_automation_scalar_duration_root as scalar


def load_tests(loader, tests, pattern):
    names = (
        'test_scalar_render_error_shape_controlled_reload_refuses_and_native_timer_expires_once',
        'test_scalar_cv_error_shape_controlled_reload_refuses_and_native_timer_expires_once',
        'test_scalar_computed_zero_shape_controlled_reload_refuses_and_native_timer_expires_once',
    )
    return unittest.TestSuite(scalar.NativeAutomationScalarDurationRootTests(name)
                              for name in names)
