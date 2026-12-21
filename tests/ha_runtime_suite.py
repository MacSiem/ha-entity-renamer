"""Run the test modules qualified for the running Home Assistant Core.

The lists in ha_runtime_suite.json were recorded by running every module in
the official Home Assistant image of each release. Modules that exercise
another Core profile, or that need a live fixture outside this repository,
are not listed for that release.

This runner is also the guardian of the test process tree, the same contract
as tests/native_unit_probe.py: it is a Linux child subreaper, it owns one
record /config/renamer-unit-<token>.pid with its pid and /proc start time, and
every module runs as its child (unittest for that module, see _UNITTEST). Fixture network
evidence (tests/mixed_fixture_census.py) accepts only processes descended from
that record, plus the container init. Run it as the container's command with
`--entrypoint python`, so no service supervisor runs beside the tests.

Usage: ha_runtime_suite.py [--job NAME]. Without --job every listed module
runs. The "jobs" table names modules that CI runs in a separate job; --job
default runs the remaining modules.
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
import uuid

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
TIMEOUT = 1200  # per module; longer limits are listed in "timeouts"
PR_SET_CHILD_SUBREAPER = 36
RECORD_DIR = Path('/config')


def _start_time(pid) -> str:
    return Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()[19]


def _adopted(guardian):
    """Processes reparented to this guardian (orphans of finished modules)."""
    pids = []
    for name in os.listdir('/proc'):
        if not name.isdigit() or int(name) == guardian:
            continue
        try:
            fields = Path('/proc', name, 'stat').read_text().rsplit(')', 1)[1].split()
        except (FileNotFoundError, ProcessLookupError, IndexError):
            continue
        if int(fields[1]) == guardian:
            pids.append(int(name))
    return pids


def _reap(guardian):
    """Stop and reap every leftover descendant before the next module starts."""
    for pid in _adopted(guardian):
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    while True:
        try:
            pid, _ = os.waitpid(-1, 0 if _adopted(guardian) else os.WNOHANG)
        except ChildProcessError:
            return
        if pid == 0:
            return


def _select(document, version, job):
    modules = document['core'][version]
    jobs = document.get('jobs', {})
    if job is None:
        return modules
    if job == 'default':
        separate = {name for names in jobs.values() for name in names}
        return [name for name in modules if name not in separate]
    if job not in jobs:
        raise KeyError(job)
    return [name for name in modules if name in jobs[job]]


# `python -m unittest <name>`, then gc.collect() and gc.freeze() before a
# normal exit. On the 2026.10.4 image (CPython 3.14.9) the collection that runs
# during interpreter finalization segfaulted after every test had passed, in
# modules that change from run to run with code layout alone (an unrelated
# fixture edit, or an extra collection, moves it to another module). Frozen
# objects are left out of that finalization collection; atexit handlers and
# module teardown still run, and a crash there still fails the module.
_UNITTEST = ('import gc, sys, unittest\n'
             'program = unittest.main(module=None, argv=["python -m unittest"] + sys.argv[1:], exit=False)\n'
             'gc.collect()\n'
             'gc.freeze()\n'
             'result = program.result\n'
             'sys.exit(5 if result.testsRun == 0 and not result.skipped\n'
             '         else 0 if result.wasSuccessful() else 1)\n')


def _run(modules, timeouts, version):
    failed = []
    for index, name in enumerate(modules, 1):
        started = time.monotonic()
        limit = timeouts.get(name, TIMEOUT)
        # Same layout as tests/native_unit_probe.py: repository root as the
        # working directory, with the repository and tests/ on sys.path.
        child = subprocess.Popen([sys.executable, '-c', _UNITTEST, name], cwd=ROOT)
        try:
            code = child.wait(timeout=limit)
            outcome = 'ok' if code == 0 else 'FAILED'
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()
            code, outcome = 1, f'TIMEOUT after {limit} s'
        _reap(os.getpid())
        print(f'[{index}/{len(modules)}] {name}: {outcome} '
              f'({time.monotonic() - started:.0f} s)', flush=True)
        if code:
            failed.append(name)
    print(f'Core {version}: {len(modules) - len(failed)}/{len(modules)} modules passed', flush=True)
    if failed:
        print('failed: ' + ', '.join(failed), flush=True)
    return 1 if failed else 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--job')
    args = parser.parse_args(argv)
    from homeassistant.const import __version__
    expected = os.environ.get('EXPECTED_CORE')
    if expected and expected != __version__:
        print(f'image runs Core {__version__}, expected {expected}', file=sys.stderr)
        return 2
    document = json.loads((HERE / 'ha_runtime_suite.json').read_text())
    if __version__ not in document['core']:
        print(f'no qualified suite for Core {__version__}', file=sys.stderr)
        return 2
    try:
        modules = _select(document, __version__, args.job)
    except KeyError:
        print(f'unknown job {args.job}', file=sys.stderr)
        return 2
    missing = [name for name in modules if not (HERE / f'{name}.py').is_file()]
    if missing:
        print('missing test modules: ' + ', '.join(missing), file=sys.stderr)
        return 2
    print(f'Core {__version__}, job {args.job or "all"}: {len(modules)} modules', flush=True)
    if not modules:
        return 0
    # Guardian: adopt orphaned grandchildren so the whole test tree stays ours.
    if ctypes.CDLL(None, use_errno=True).prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), 'cannot establish the suite subreaper')
    token = uuid.uuid4().hex
    record = RECORD_DIR / f'renamer-unit-{token}.pid'
    with open(os.open(record, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as stream:
        json.dump({'pid': os.getpid(), 'start': _start_time(os.getpid()), 'token': token}, stream)
    try:
        return _run(modules, document.get('timeouts', {}), __version__)
    finally:
        record.unlink()
        _reap(os.getpid())


if __name__ == '__main__':
    sys.exit(main())
