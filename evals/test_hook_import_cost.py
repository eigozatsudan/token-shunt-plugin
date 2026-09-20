"""Hooks must not pay for `tempfile` and `hashlib` before they decide.

Both are imported only to build a session state path, and most invocations
never reach one: a Stop hook that is not on the relapse path, a reader
contract hook whose agent is not the bulk-reader. Loading them costs about
10 ms of the ~38 ms a hook invocation takes (reviews/hook-startup-cost-2026-09-20.md).

The assertion is the fact, not the clock: a timing test on a shared machine
is a flaky test. `tempfile` also drags in `shutil`, so leaving it at module
scope is the expensive half; `hashlib` is pinned with it so a deferral that
moves only one is still caught.
"""
import subprocess
import sys
import unittest
from pathlib import Path

HOOKS = Path(__file__).resolve().parents[1] / 'plugin/hooks'
DEFERRED = ('tempfile', 'hashlib')

# Entry points with a hyphen in the name cannot be reached by an `import`
# statement, so every module here is loaded the same way: by file path.
MODULES = ('sendback_stop.py', 'delegated_paths.py', 'intake_ledger.py',
           'check-grep-bounds', 'check-reader-contract')

# A file with no `.py` suffix has no loader of its own, so name one: this is
# how check-file-size loads `write-hook-log` in the plugin itself.
PROBE = '''
import importlib.util, sys
from importlib.machinery import SourceFileLoader
sys.path.insert(0, %r)
loader = SourceFileLoader('probe', %r)
spec = importlib.util.spec_from_loader(loader.name, loader)
module = importlib.util.module_from_spec(spec)
loader.exec_module(module)
print(' '.join(sorted(n for n in %r if n in sys.modules)))
'''


class HookImportCostTest(unittest.TestCase):
    def loaded(self, name):
        """The deferred modules `name` pulls in, in a fresh interpreter."""
        source = PROBE % (str(HOOKS), str(HOOKS / name), DEFERRED)
        done = subprocess.run([sys.executable, '-c', source],
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.split()

    def test_no_hook_module_loads_them_at_import(self):
        for name in MODULES:
            with self.subTest(module=name):
                self.assertEqual(self.loaded(name), [])

    def test_the_probe_sees_them_when_they_are_loaded(self):
        """The probe reports an empty list when a module is clean; this shows
        an empty list also means it looked."""
        self.assertEqual(self.loaded('check-file-size'), [])
        source = PROBE % (str(HOOKS), str(HOOKS / 'sendback_session.py'),
                          ('json', 'os'))
        done = subprocess.run([sys.executable, '-c', source],
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(done.stdout.split(), ['json', 'os'])


if __name__ == '__main__':
    unittest.main()
