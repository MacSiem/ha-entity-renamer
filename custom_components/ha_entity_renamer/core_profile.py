"""Home Assistant Core profile used by the native readers and writers.

Every module that depends on Core internals reads ``__version__`` from here
instead of ``homeassistant.const``. The value is the qualified profile whose
internal formats the code was written and tested against:

* a qualified Core release uses its own profile;
* a Core release whose internals were compared with a qualified one uses that
  profile (``ALIASES``);
* any other release at or above the minimum uses the closest older qualified
  profile and is reported as untested. The structural checks of each native
  reader and writer still refuse before any effect when the stored formats
  differ from that profile.

``__version__`` is resolved on every import (PEP 562), so tests that switch
``homeassistant.const.__version__`` see the matching profile.
"""
from __future__ import annotations

QUALIFIED = ('2025.6.0', '2026.10.2', '2026.10.4', '2026.11.0', '2026.11.1', '2026.11.3',
             '2026.12.0b2', '2026.12.0b3', '2026.12.0', '2026.12.1', '2026.12.2', '2026.12.3')
# 2026.12.0: registries, storage, config entries, Energy, Lovelace and the
# Utility Meter sources are byte-identical to 2026.12.0b3; the trigger helper
# refactor keeps the same validated configuration.
# 2026.11.3: of every pinned Core file only helpers/config_validation.py
# differs from 2026.11.1 (an invalid-config log message names the keys of the
# section instead of printing it); release_pins swaps that one digest.
# 2026.12.1 and 2026.12.2: every pinned Core file is byte-identical to 2026.12.0.
ALIASES = {'2026.12.0': '2026.12.0b3', '2026.12.1': '2026.12.0b3', '2026.12.2': '2026.12.0b3',
           '2026.11.3': '2026.11.1'}
RELEASE_PINS = {'2026.11.3': {'helpers/config_validation.py': (
    'ab472221aaac1bb03652ec48f47591580f8f14d0bd0f1e4bc9926bc39b6a6f08',
    '78b725723b4ca3f03ed90f5d00b4e853b5f90b57db582f52ba292f23cb944006')}}
MINIMUM = '2025.6.0'
# Core 2026.12 profiles. 2026.12.3 keeps its own profile: seven pinned Core
# files differ from 2026.12.0 (bug fixes reviewed in CORE_123_PINS), so its
# pins are the 2026.12.0 pins with exactly those files replaced.
CORE_12 = ('2026.12.0b3', '2026.12.3')
CORE_123_PINS = {
    'core.py': '3e145b46f555909abd2b160fece92936e37270b60f966b86b74375d21bc364aa',
    'components/automation/util.py': 'c21e28a1a7c4c260d21763dff87a9d9b86422b21934e7469136ef1fde53ac74e',
    'components/homekit/__init__.py': '104bb41173a9d030017fa8f848e0d7e018589f2b43381f5b7c554dd87be0c467',
    'components/script/entity.py': '7e7b5b99a8de36ad157c55f83fcbdf0742cb8989465f7da17a3c65b29087c77e',
    'components/template/config.py': 'fe5bbee45032faecc446c3a2fbacfc09b41b2dbf413e60145ee7b7dd66d79c46',
    'components/utility_meter/sensor.py': '52e5c6e97631be801800f46cfc69d956b78e8d189163eba0334b368ecee4f6df',
    'components/integration/sensor.py': 'bb179f9891241a5c9114e186a5ad564c4644b9a48127291e3d3ec2ff0e344b5d',
}
CORE_120_PINS = {
    'core.py': 'cf2ec4cc9c72ec948b16f3aed56eb0d4525a5bebfb6765a3ab37f5d24d2f4ed9',
    'components/automation/util.py': '06bba3b86144c5e8c4ddc5fd99c62755bd13c38e6344f0941cd433cb776e1f83',
    'components/homekit/__init__.py': 'f35ccdf9f99c4293d9e32e64638ac9f76e07a9a02a3a0d1f08f2fe6d6b69e47e',
    'components/script/entity.py': '223ac2de9c918ee6d1519de12080f53aea890b447590b350ff55690215ec64af',
    'components/template/config.py': 'fe11086ea475f53fd5a38b8a030f3faeef918d6e49a26d510af93ecd30a6efab',
    'components/utility_meter/sensor.py': 'aec49f34349483053ad0b5d9187ae18330084e3b923e1a51e7196b2d44349f16',
    'components/integration/sensor.py': '4d1daa72ce8ae4c200702ed5199c272b091a69ac329902fafa94cf190cdff07f',
}


def pins_123(table):
    """2026.12.3 pins from a 2026.12.0 table: replace only the reviewed files.

    A table entry for one of those files must carry the 2026.12.0 digest, so a
    stale or foreign digest is never carried over to 2026.12.3.
    """
    result = dict(table)
    for path, digest in table.items():
        if path in CORE_123_PINS:
            if digest != CORE_120_PINS[path]:
                raise ValueError('core_123_base_pin_mismatch')
            result[path] = CORE_123_PINS[path]
    return result


def release_pins(table):
    """Pins of the installed release for a table of its profile's pins.

    Only a listed file whose profile digest is in the table is swapped.
    """
    result = dict(table)
    for path, (base, actual) in RELEASE_PINS.get(actual_version(), {}).items():
        if result.get(path) == base:
            result[path] = actual
    return result


def _key(version: str) -> tuple:
    """Order Core versions; a beta sorts before its release."""
    head, _, beta = version.partition('b')
    parts = tuple(int(part) for part in head.split('.'))
    return parts + ((0, int(beta)) if beta else (1, 0))


def resolve(actual: str) -> tuple[str | None, bool]:
    """Return (profile, qualified) for a Core version string."""
    if actual in QUALIFIED:
        return ALIASES.get(actual, actual), True
    try:
        key = _key(actual)
    except ValueError:
        return None, False
    if key < _key(MINIMUM):
        return None, False
    older = [version for version in QUALIFIED if _key(version) <= key]
    if not older:
        return None, False
    profile = max(older, key=_key)
    return ALIASES.get(profile, profile), False


def actual_version() -> str:
    from homeassistant.const import __version__ as actual
    return actual


def status() -> dict:
    """Core version facts shown to administrators."""
    actual = actual_version()
    profile, qualified = resolve(actual)
    return {'core_version': actual, 'core_profile': profile,
            'core_qualified': qualified, 'core_supported': profile is not None,
            'qualified_versions': [v for v in QUALIFIED if 'b' not in v]}


def __getattr__(name: str):
    if name == '__version__':
        profile, _ = resolve(actual_version())
        # An unsupported Core keeps its own string so every gate refuses.
        return profile or actual_version()
    raise AttributeError(name)
