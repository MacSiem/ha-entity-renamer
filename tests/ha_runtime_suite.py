"""Run the test modules qualified for the running Home Assistant Core.

The lists in ha_runtime_suite.json were recorded by running every module in
the official Home Assistant image of each release. Modules that exercise
another Core profile, or that need a live fixture outside this repository,
are not listed for that release.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
TIMEOUT = 600


def main() -> int:
    from homeassistant.const import __version__
    expected = os.environ.get('EXPECTED_CORE')
    if expected and expected != __version__:
        print(f'image runs Core {__version__}, expected {expected}', file=sys.stderr)
        return 2
    suites = json.loads((HERE / 'ha_runtime_suite.json').read_text())['core']
    if __version__ not in suites:
        print(f'no qualified suite for Core {__version__}', file=sys.stderr)
        return 2
    modules = suites[__version__]
    missing = [name for name in modules if not (HERE / f'{name}.py').is_file()]
    if missing:
        print('missing test modules: ' + ', '.join(missing), file=sys.stderr)
        return 2
    # One process per module: some modules replace Core modules in sys.modules.
    failed = []
    for index, name in enumerate(modules, 1):
        started = time.monotonic()
        # Same layout as tests/native_unit_probe.py: repository root as the
        # working directory, with the repository and tests/ on sys.path.
        try:
            code = subprocess.run([sys.executable, '-m', 'unittest', name], cwd=ROOT,
                                  timeout=TIMEOUT, check=False).returncode
            outcome = 'ok' if code == 0 else 'FAILED'
        except subprocess.TimeoutExpired:
            code, outcome = 1, f'TIMEOUT after {TIMEOUT} s'
        print(f'[{index}/{len(modules)}] {name}: {outcome} '
              f'({time.monotonic() - started:.0f} s)', flush=True)
        if code:
            failed.append(name)
    print(f'Core {__version__}: {len(modules) - len(failed)}/{len(modules)} modules passed', flush=True)
    if failed:
        print('failed: ' + ', '.join(failed), flush=True)
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
