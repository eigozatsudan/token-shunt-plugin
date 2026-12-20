"""Run both shipped adapters against identical events with telemetry on and off."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]


class CostPredictionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bundle = tempfile.TemporaryDirectory()
        cls.hooks = {}
        for client, archive, prefix in [('claude', 'token-shunt.zip', ''),
                                        ('codex', 'token-shunt-codex.zip', 'plugins/token-shunt/')]:
            dest = Path(cls.bundle.name) / client
            with zipfile.ZipFile(ROOT / archive) as z:
                for item in z.infolist():
                    if item.filename.startswith(prefix + 'hooks/') and not item.is_dir():
                        Path(z.extract(item, dest)).chmod(item.external_attr >> 16 & 0o777)
            cls.hooks[client] = dest / prefix / 'hooks'

    @classmethod
    def tearDownClass(cls):
        cls.bundle.cleanup()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.log = self.root / 'predictions'
        self.source = self.root / 'private-source.ts'
        self.source.write_text('secret body\n' * 400)
        self.wc = dict(command="wc -lc -- '%s'" % self.source)

    def invoke(self, client, name, inp, log=None, settings=None, **extra):
        env = dict(PATH=os.environ['PATH'], HOME=str(self.root), TMPDIR=str(self.root),
                   PYTHONDONTWRITEBYTECODE='1')
        if log is not None:
            env['TOKEN_SHUNT_COST_LOG'] = str(log)
        for key, value in (settings or {}).items():
            env['TOKEN_SHUNT_COST_' + key] = str(value)
        event = dict(hook_event_name='PreToolUse', tool_name=name, tool_input=inp,
                     session_id='private-session', turn_id='private-turn',
                     tool_use_id='private-call', cwd=str(self.root))
        event.update(extra)
        hook = 'codex_hook.py' if client == 'codex' else (
            'check-file-size' if name == 'Read' else 'check-agent-model')
        result = subprocess.run([sys.executable, '-B', str(self.hooks[client] / hook)],
                                cwd=self.root, env=env, text=True, input=json.dumps(event),
                                capture_output=True, timeout=10, check=True)
        self.assertEqual(result.stderr, '')
        return result.stdout

    def records(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def test_opt_in_private_and_no_duplicate_from_codex_range_scanner(self):
        self.assertEqual(self.invoke('codex', 'Bash', self.wc), '')
        self.assertFalse(self.log.exists())
        self.invoke('codex', 'Bash', self.wc, self.log)
        self.invoke('codex', 'Bash', self.wc, self.log, hook_event_name='PostToolUse')
        self.invoke('codex', 'Bash', self.wc, self.log, agent_id='worker')
        self.invoke('codex', 'Bash', dict(command="sed -n '1,2p' -- '%s'" % self.source), self.log)
        self.invoke('codex', 'Bash', dict(command='wc -lc -- /a # TOKEN_SHUNT_WRITER /b'), self.log)
        row, = self.records()
        self.assertEqual(row['prediction'], 'direct_lower')
        self.assertEqual(row['direct_minus_delegated'], [-3.62667, -3.00336])
        self.assertEqual(row['session_id_hash'], hashlib.sha256(b'private-session').hexdigest()[:24])
        self.assertEqual(self.log.stat().st_mode & 0o077, 0)
        for fragment in ('private-', 'secret body', 'wc -lc', str(self.root)):
            self.assertNotIn(fragment, self.log.read_text())

    def test_scenarios_and_strict_boundaries(self):
        for retained, requests, hit, expected in [
            (10000, 1, None, 'direct_lower'), (10000, 5, 0, 'direct_higher'),
            (10000, 5, 90, 'direct_lower'), (10000, 5, None, 'uncertain'),
            (10000, 37, None, 'direct_higher'), (362667, 1, 100, 'uncertain'),
            (362668, 1, 100, 'direct_higher'), (0, 10, 100, 'direct_lower')]:
            with self.subTest(retained=retained, requests=requests, hit=hit):
                env = dict(RETAINED_TOKENS=retained, REQUESTS=requests)
                if hit is not None:
                    env['CACHED_PERCENT'] = hit
                self.assertEqual(self.invoke('codex', 'Bash', self.wc, self.log, env), '')
                self.assertEqual(self.records()[-1]['prediction'], expected)

    def test_invalid_or_incomplete_scenarios_abstain(self):
        for invalid in [dict(REQUESTS=3), dict(RETAINED_TOKENS=-1), dict(CACHED_PERCENT=101),
                        dict(REQUESTS='hi'), dict(REQUESTS='9' * 300)]:
            self.assertEqual(self.invoke('codex', 'Bash', self.wc, self.log, invalid), '')
            self.assertEqual(self.records()[-1]['prediction'], 'uncertain')
            self.assertNotIn('direct_minus_delegated', self.records()[-1])

    def test_claude_read_and_agent_unchanged_and_worker_excluded(self):
        for tool, inp, denied in [
                ('Read', dict(file_path=str(self.source)), True),
                ('Read', dict(file_path=str(self.source), offset=10, limit=2), False),
                ('Agent', dict(subagent_type='token-shunt:bulk-reader', prompt='secret body'), True),
                ('Task', dict(subagent_type='token-shunt:bulk-reader', model='haiku'), False)]:
            off = self.invoke('claude', tool, inp)
            on = self.invoke('claude', tool, inp, self.log)
            self.assertEqual(on, off)
            self.assertEqual(bool(on), denied)
        self.invoke('claude', 'Read', dict(file_path=str(self.source)), self.log,
                    agent_type='token-shunt:bulk-reader')
        self.invoke('claude', 'Agent', dict(subagent_type='unrelated'), self.log)
        self.assertEqual([r['trigger'] for r in self.records()],
                         ['read', 'range', 'reader_launch', 'reader_launch'])
        for r in self.records():
            self.assertEqual((r['unit'], r['prediction']), ('usd', 'uncertain'))
        self.assertNotIn('secret body', self.log.read_text())

    def test_log_errors_do_not_change_protocol_or_override_denial(self):
        os.mkfifo(self.root / 'fifo')
        (self.root / 'link').symlink_to(self.source)
        original = self.source.read_bytes()
        for target in (self.root/'missing/log', self.root/'fifo', self.root/'link',
                       '/dev/stdout', '/dev/stderr', 'relative.jsonl'):
            self.assertEqual(self.invoke('codex', 'Bash', self.wc, target), '')
            inp = dict(file_path=str(self.source))
            self.assertEqual(self.invoke('claude', 'Read', inp, target),
                             self.invoke('claude', 'Read', inp))
        self.assertEqual(self.source.read_bytes(), original)
        self.assertFalse((self.root / 'relative.jsonl').exists())


if __name__ == '__main__':
    unittest.main()
