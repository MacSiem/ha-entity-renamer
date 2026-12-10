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

QUALIFIED = ('2025.6.0', '2026.10.2', '2026.10.4', '2026.11.0', '2026.11.1',
             '2026.12.0b2', '2026.12.0b3', '2026.12.0')
# 2026.12.0: registries, storage, config entries, Energy, Lovelace and the
# Utility Meter sources are byte-identical to 2026.12.0b3; the trigger helper
# refactor keeps the same validated configuration.
ALIASES = {'2026.12.0': '2026.12.0b3'}
MINIMUM = '2025.6.0'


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
