"""Core releases the native tests qualify (homeassistant.const.__version__).

Core 2026.12.0, 2026.12.1 and 2026.12.2 run on the 2026.12.0b3 profile (core_profile.ALIASES);
2026.12.3 has its own profile with the reviewed 2026.12.3 source pins.
Core 2026.11.3 runs on the 2026.11.1 profile (one reviewed source pin swap).
"""
CORE_12 = ('2026.12.0b3', '2026.12.0', '2026.12.1', '2026.12.2', '2026.12.3')
CORE_11 = ('2026.11.0', '2026.11.1', '2026.11.3')
NATIVE = ('2025.6.0', '2026.10.2', '2026.10.4') + CORE_11 + CORE_12
