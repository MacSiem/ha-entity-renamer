"""Core's own delayed Store writes are settled before a fixture snapshot.

Regression for CI flakes on 44f757d: test_mixed_fixture_census_native saw
file_membership ['.storage/http'] (Core 2025.6.0 writes it 180 s after start)
and ['.storage/repairs.issue_registry'] (10 s delay) between ORIGINAL and a
later snapshot, although no rename touched those files.
"""
import asyncio
import sys
import types
import unittest
from unittest import mock

import mixed_fixture_census


class _Store:
    def __init__(self, hass, key, pending):
        self.hass, self.key = hass, key
        self._data = {'data_func': lambda: {}} if pending else None
        self._delay_handle = object() if pending else None
        self.writes = 0

    async def _async_handle_write_data(self, *_args):
        self._delay_handle = None
        if self._data is None:
            return
        self._data = None
        self.writes += 1


class _Hass:
    def __init__(self):
        self.blocks = 0

    async def async_block_till_done(self):
        self.blocks += 1


def _modules():
    storage = types.ModuleType('homeassistant.helpers.storage')
    storage.Store = _Store
    helpers = types.ModuleType('homeassistant.helpers')
    helpers.storage = storage
    ha = types.ModuleType('homeassistant')
    ha.helpers = helpers
    return {'homeassistant': ha, 'homeassistant.helpers': helpers,
            'homeassistant.helpers.storage': storage}


class SettleCoreDelayedStoresTests(unittest.TestCase):
    def run_settle(self, hass, **kwargs):
        with mock.patch.dict(sys.modules, _modules()):
            return asyncio.run(mixed_fixture_census.settle_core_delayed_stores(hass, **kwargs))

    def test_writes_only_pending_core_stores_of_this_hass(self):
        hass, other = _Hass(), _Hass()
        http = _Store(hass, 'http', True)
        issues = _Store(hass, 'repairs.issue_registry', True)
        idle = _Store(hass, 'repairs.issue_registry', False)
        product = _Store(hass, 'ha_entity_renamer.prepared', True)
        foreign = _Store(other, 'http', True)
        self.assertEqual(self.run_settle(hass), ['http', 'repairs.issue_registry'])
        self.assertEqual((http.writes, issues.writes, idle.writes), (1, 1, 0))
        self.assertIsNone(http._data)
        self.assertIsNone(http._delay_handle)
        # Product and foreign-instance stores are never written by the fixture.
        self.assertEqual((product.writes, foreign.writes), (0, 0))
        self.assertIsNotNone(product._data)
        self.assertIsNotNone(foreign._data)
        self.assertGreaterEqual(hass.blocks, 2)

    def test_idempotent_when_nothing_is_pending(self):
        hass = _Hass()
        http = _Store(hass, 'http', True)
        self.assertEqual(self.run_settle(hass), ['http'])
        self.assertEqual(self.run_settle(hass), [])
        self.assertEqual(http.writes, 1)

    def test_refuses_a_store_that_stays_pending(self):
        hass = _Hass()
        stuck = _Store(hass, 'http', True)
        async def no_write(*_args):
            return None
        stuck._async_handle_write_data = no_write
        with self.assertRaisesRegex(AssertionError, 'core delayed store unsettled: http'):
            self.run_settle(hass)


if __name__ == '__main__':
    unittest.main()
