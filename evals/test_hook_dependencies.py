"""The Read and Agent|Task hooks must decide without jq and without Bash.

Until 2026-09-20 `check-file-size` and `check-agent-model` were bash+jq and
answered `token-shunt: jq is required` / exit 2 on a PATH without jq, which
blocks the tool call outright. stock macOS ships bash 3.2, so the same two
hooks also refused every Read and every Agent/Task there.

The deny cases alone would pass for a hook that denies everything, so each
hook is exercised on both sides of its decision.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
HOOKS = ROOT / 'plugin/hooks'
PORTED = ('check-file-size', 'check-agent-model')


class HookDependencyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='shunt-deps-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        # python3 alone: the interpreter `#!/usr/bin/env python3` resolves,
        # and nothing else the hooks might reach for.
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        python3 = shutil.which('python3')
        self.assertIsNotNone(python3, 'python3 is required to run the hooks')
        os.symlink(python3, self.bin / 'python3')
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith('TOKEN_SHUNT_')}
        self.env['PATH'] = str(self.bin)

    def run_hook(self, hook, event):
        result = subprocess.run([str(HOOKS / hook)], input=json.dumps(event),
                                text=True, capture_output=True, env=self.env,
                                cwd=self.root, timeout=30)
        self.assertEqual(result.returncode, 0,
                         'exit %d: %s' % (result.returncode, result.stderr))
        self.assertEqual(result.stderr, '')
        return result.stdout

    def decision(self, stdout):
        return json.loads(stdout)['hookSpecificOutput']['permissionDecision']

    def test_the_stripped_path_really_has_no_jq_and_no_bash(self):
        for tool in ('jq', 'bash', 'sh', 'awk', 'head', 'stat', 'date'):
            self.assertIsNone(shutil.which(tool, path=str(self.bin)), tool)

    def test_read_is_denied_over_the_threshold_without_jq(self):
        big = self.root / 'big.txt'
        big.write_bytes(b'x\n' * 400)
        stdout = self.run_hook('check-file-size',
                               {'tool_input': {'file_path': str(big)}})
        self.assertEqual(self.decision(stdout), 'deny')

    def test_read_passes_under_the_threshold_without_jq(self):
        small = self.root / 'small.txt'
        small.write_bytes(b'x\n' * 10)
        self.assertEqual(self.run_hook(
            'check-file-size', {'tool_input': {'file_path': str(small)}}), '')

    def test_worker_launch_with_an_explicit_model_passes_without_jq(self):
        self.assertEqual(self.run_hook('check-agent-model', {'tool_input': {
            'subagent_type': 'token-shunt:bulk-reader',
            'model': 'haiku'}}), '')

    def test_worker_launch_without_a_model_is_denied_without_jq(self):
        stdout = self.run_hook('check-agent-model', {'tool_input': {
            'subagent_type': 'token-shunt:bulk-reader'}})
        self.assertEqual(self.decision(stdout), 'deny')

    def test_the_ported_hooks_are_python_entry_points(self):
        for hook in PORTED:
            source = (HOOKS / hook).read_text(encoding='utf-8')
            with self.subTest(hook=hook):
                self.assertTrue(source.startswith('#!/usr/bin/env python3\n'))
                self.assertTrue(os.access(HOOKS / hook, os.X_OK))


if __name__ == '__main__':
    unittest.main()
