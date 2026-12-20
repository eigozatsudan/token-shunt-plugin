import importlib.machinery
import importlib.util
from pathlib import Path
import unittest
import concurrent.futures
import json
import os
import subprocess
import shutil
import tempfile
import uuid
import fcntl
import hashlib
from unittest.mock import patch

path = Path(__file__).resolve().parents[1] / 'plugin/hooks/check-reader-contract'
loader = importlib.machinery.SourceFileLoader('reader_contract', str(path))
spec = importlib.util.spec_from_loader(loader.name, loader)
hook = importlib.util.module_from_spec(spec)
# Execute the source directly so loading this extensionless hook cannot leave
# bytecode inside the distributable plugin tree.
exec(compile(path.read_bytes(), str(path), 'exec'), hook.__dict__)


class ReaderContractTests(unittest.TestCase):
    def setUp(self):
        self.state = {'calls': 0, 'paths': {}}

    def pre(self, id='r', offset=1, limit=259, path='/a'):
        return hook.transition(self.state, {'hook_event_name': 'PreToolUse',
            'tool_use_id': id, 'tool_input': {'file_path': path, 'offset': offset, 'limit': limit}})

    def post(self, id='r', start=1, count=175, total=518):
        return hook.transition(self.state, {'hook_event_name': 'PostToolUse',
            'tool_use_id': id, 'tool_response': {'type': 'text', 'file': {
                'startLine': start, 'numLines': count, 'totalLines': total}}})

    def failure(self, id='r'):
        return hook.transition(self.state, {'hook_event_name': 'PostToolUseFailure',
            'tool_use_id': id, 'error': 'File content (30000 tokens) exceeds maximum allowed tokens (25000)'})

    def test_actual_endpoint_not_requested_endpoint(self):
        self.assertIsNone(self.pre())
        self.post()
        self.assertIsNotNone(self.pre(id='bad', offset=260))
        self.assertIsNone(self.pre(id='good', offset=176))

    def test_floor_half_and_no_overlap(self):
        self.pre(); self.failure()
        self.assertIsNotNone(self.pre(id='ceil', limit=130))
        self.assertIsNone(self.pre(id='floor', limit=129))
        self.post(id='floor', count=129)
        self.assertIsNotNone(self.pre(id='overlap', offset=129))
        self.assertIsNone(self.pre(id='next', offset=130))

    def test_a_limit_below_the_floor_half_is_allowed(self):
        # Asking for less than the mandated retry never pulls more body, and
        # refusing it costs the worker a call it cannot spare (the live
        # 9346d19 A/B lost three invocations this way). Only asking for more
        # is a protocol error.
        self.pre(); self.failure()
        self.assertIsNone(self.pre(id='smaller', limit=50))
        self.post(id='smaller', count=50)
        self.assertEqual(51, self.state['paths']['/a']['next'])
        self.assertNotIn('retry', self.state['paths']['/a'])

    def test_a_smaller_limit_that_fails_halves_from_the_attempt(self):
        self.pre(); self.failure()
        self.assertIsNone(self.pre(id='smaller', limit=50))
        self.failure(id='smaller')
        self.assertEqual(25, self.state['paths']['/a']['retry'])
        self.assertIsNotNone(self.pre(id='over', limit=26))
        self.assertIsNone(self.pre(id='under', limit=25))

    def test_an_unbounded_read_after_a_refusal_is_still_refused(self):
        # None is not a small limit: it is the whole remaining file, which is
        # what failed in the first place.
        self.pre(); self.failure()
        message = self.pre(id='whole', limit=None)
        self.assertIsNotNone(message)
        self.assertIn('limit=129', message)

    def test_pending_read_cannot_be_cleared_by_denied_call(self):
        self.pre()
        self.assertIsNotNone(self.pre(id='parallel', path='/b'))
        self.failure('parallel')
        self.assertEqual('r', self.state['pending']['id'])
        self.post()
        self.assertIsNone(self.pre(id='next', offset=176))

    def test_orphan_expiry_stops_invocation_and_preserves_budget(self):
        with patch.object(hook.time, 'time', return_value=1000):
            self.pre()
        with patch.object(hook.time, 'time', return_value=1299):
            self.assertIn('still pending', self.pre('live', path='/b'))
        with patch.object(hook.time, 'time', return_value=1300):
            self.assertIn('stop this invocation partial', self.pre('other', path='/b'))
        self.assertEqual(3, self.state['calls'])
        self.assertTrue(self.state['paths']['/a']['stopped'])
        self.assertEqual(1, self.state['paths']['/a']['next'])
        self.post('r')  # A late orphan result cannot reopen a stopped invocation.
        self.assertIsNone(self.state['pending'])
        self.assertEqual(1, self.state['paths']['/a']['next'])
        self.assertIn('stop this invocation partial', self.pre('old', path='/a'))
        self.assertNotIn('/b', self.state['paths'])

    def test_legacy_pending_gets_full_grace_period(self):
        self.pre()
        del self.state['pending']['started_at']
        with patch.object(hook.time, 'time', return_value=1000):
            self.assertIn('still pending', self.pre('legacy', path='/b'))
        with patch.object(hook.time, 'time', return_value=1299):
            self.assertIn('still pending', self.pre('live', path='/b'))
        with patch.object(hook.time, 'time', return_value=1300):
            self.assertIn('stop this invocation partial', self.pre('other', path='/b'))
        self.assertEqual(4, self.state['calls'])
        self.assertTrue(self.state['paths']['/a']['stopped'])

    def test_expiry_does_not_reset_exhausted_budget(self):
        self.pre()
        self.state['calls'] = 6
        self.state['pending']['started_at'] = 0
        self.assertIn('budget exhausted', self.pre('other', path='/b'))
        self.assertEqual(6, self.state['calls'])
        self.assertTrue(self.state['paths']['/a']['stopped'])

    def test_six_attempts_across_files_including_refusals(self):
        for i in range(6):
            self.assertIsNone(self.pre(str(i), limit=64 // (2**i)))
            self.failure(str(i))
        self.assertIn('budget exhausted', self.pre('seventh', path='/b'))

    def test_unknown_result_and_limit_one_refusal_stop(self):
        self.pre(limit=1); self.failure()
        self.assertIsNotNone(self.pre('again', limit=1))
        self.setUp()
        self.pre(); self.post(count=0)
        self.assertIsNotNone(self.pre('again'))

    def test_stopped_and_retry_state_survive_path_aliases(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'source'
            source.write_text('body')
            link = Path(directory) / 'link'
            link.symlink_to(source)
            self.pre(path=str(source)); self.post(count=0)
            for alias in (str(source.parent) + '/./source',
                          str(source.parent) + '//source', str(link)):
                self.assertIn('No further Read', self.pre(path=alias))
            self.setUp()
            self.pre(path=str(source), limit=20); self.failure()
            self.assertIn('limit=10', self.pre(path=str(link), limit=20))
            self.assertIsNone(self.pre(path=str(link), limit=10))

    def test_max_three_paths(self):
        for i in range(3):
            self.assertIsNone(self.pre(str(i), path='/'+str(i)))
            self.post(str(i), count=1, total=1)
        self.assertIsNotNone(self.pre('fourth', path='/fourth'))


class RuntimeHookTests(unittest.TestCase):
    def test_held_state_lock_fails_closed_before_hook_timeout(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / ('token-shunt-reader-%s' % os.getuid())
            root.mkdir(mode=0o700)
            key = hashlib.sha256(b'session\0worker').hexdigest()
            state_path = root / (key + '.json')
            initial = json.dumps({'calls': 2, 'paths': {}})
            state_path.write_text(initial)
            with state_path.open('r+') as source:
                fcntl.flock(source, fcntl.LOCK_EX)
                event = {'hook_event_name': 'PreToolUse', 'session_id': 'session',
                         'agent_id': 'worker', 'agent_type': 'token-shunt:bulk-reader',
                         'tool_use_id': 'r', 'tool_input': {'file_path': '/a'}}
                result = subprocess.run([str(path)], input=json.dumps(event),
                    text=True, capture_output=True, env=dict(os.environ, TMPDIR=directory),
                    timeout=2)
            self.assertEqual(2, result.returncode)
            self.assertIn('state is busy', result.stderr)
            self.assertEqual(initial, state_path.read_text())

    def test_malformed_events_fail_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            base = {'hook_event_name': 'PreToolUse', 'session_id': 'session',
                    'agent_id': 'worker', 'agent_type': 'token-shunt:bulk-reader',
                    'tool_use_id': 'r', 'tool_input': {'file_path': '/a'}}
            for event in ([], None, dict(base, tool_input=[]), dict(base, tool_input=None),
                          dict(base, session_id=[]), dict(base, agent_id=123)):
                with self.subTest(event=event):
                    result = subprocess.run([str(path)], input=json.dumps(event),
                        text=True, capture_output=True, env=dict(os.environ, TMPDIR=directory))
                    self.assertEqual(2, result.returncode, result.stderr)
                    self.assertIn('token-shunt:', result.stderr)
                    self.assertNotIn('Traceback', result.stderr)

    def test_deep_json_fails_closed_without_traceback(self):
        result = subprocess.run([str(path)], input='[' * 100000 + '0' + ']' * 100000,
                                text=True, capture_output=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn('token-shunt:', result.stderr)
        self.assertNotIn('Traceback', result.stderr)

    def test_malformed_nested_response_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            env = dict(os.environ, TMPDIR=directory)
            for i, file in enumerate(([], None)):
                base = {'session_id': 'session', 'agent_id': str(i),
                        'agent_type': 'token-shunt:bulk-reader', 'tool_use_id': 'r',
                        'tool_input': {'file_path': '/a'}}
                def invoke(event):
                    return subprocess.run([str(path)], input=json.dumps(event),
                        text=True, capture_output=True, env=env)
                self.assertEqual(0, invoke(dict(base, hook_event_name='PreToolUse')).returncode)
                result = invoke(dict(base, hook_event_name='PostToolUse',
                    tool_response={'type': 'text', 'file': file}))
                self.assertEqual(2, result.returncode, result.stderr)
                self.assertNotIn('Traceback', result.stderr)

    def test_registered_read_gate_without_python(self):
        """Without python3 the whole Read chain fails to launch (2026-09-20).

        check-file-size used to be bash+jq, so a missing python3 still left
        it running and it answered a bulk-reader Read with exit 2 -- the
        contract hook could not be skipped by removing python3. It is
        python3 itself now, so every hook registered on Read fails to start,
        for every agent. None of them returns a decision, which is the part
        that is certain: the Read size gate and the reader contract are then
        absent, not enforced. How the CLI treats a hook that fails to launch
        is unverified on a real harness (README 「依存不足からの復旧・無効化」).
        """
        hooks = json.loads((path.parent / 'hooks.json').read_text())['hooks']['PreToolUse']
        commands = [h['command'] for entry in hooks if entry['matcher'] == 'Read'
                    for h in entry['hooks']]
        self.assertTrue(any('check-file-size' in c for c in commands))
        with tempfile.TemporaryDirectory() as directory:
            for name in ('bash', 'cat', 'jq'):
                os.symlink(shutil.which(name), Path(directory) / name)
            env = dict(os.environ, PATH=directory,
                       CLAUDE_PLUGIN_ROOT=str(path.parent.parent))
            for agent in ('token-shunt:bulk-reader', 'token-shunt:code-writer',
                          'parent'):
                event = {'agent_type': agent, 'tool_input': {}}
                for command in commands:
                    result = subprocess.run(['/bin/bash', '-c', command],
                        input=json.dumps(event), text=True,
                        capture_output=True, env=env)
                    with self.subTest(agent=agent, command=command):
                        self.assertNotEqual(result.returncode, 0)
                        self.assertNotIn('"permissionDecision"',
                                         result.stdout.replace(' ', ''))

    def test_parallel_processes_share_budget_and_pending_state(self):
        with tempfile.TemporaryDirectory() as directory:
            env = dict(os.environ, TMPDIR=directory)
            session = str(uuid.uuid4())
            def invoke(i, agent='worker'):
                event = {'hook_event_name': 'PreToolUse', 'session_id': session,
                         'agent_id': agent, 'agent_type': 'token-shunt:bulk-reader',
                         'tool_use_id': str(i), 'tool_input': {'file_path': '/a', 'limit': 20}}
                return subprocess.run([str(path)], input=json.dumps(event),
                                      text=True, capture_output=True, env=env)
            with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
                results = list(pool.map(invoke, range(8)))
            self.assertTrue(all(r.returncode == 0 for r in results))
            self.assertEqual(1, sum(not r.stdout for r in results))
            self.assertEqual(7, sum('permissionDecision' in r.stdout for r in results))
            self.assertEqual('', invoke('independent', 'other-worker').stdout)

    def test_whole_single_line_refusal_allows_one_bounded_retry(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'one-line'
            source.write_text('x' * 70000)
            state = {'calls': 0, 'paths': {}}
            base = {'tool_use_id': 'first', 'tool_input': {'file_path': str(source)}}
            hook.transition(state, dict(base, hook_event_name='PreToolUse'))
            hook.transition(state, dict(base, hook_event_name='PostToolUseFailure',
                error='File content exceeds maximum allowed tokens'))
            self.assertEqual(1, state['paths'][str(source)]['retry'])


class DeclaredScopeTests(unittest.TestCase):
    """A Read outside the paths this invocation was given is refused.

    The scope comes from the worker's own transcript (plugin/hooks/reader_scope.py);
    these tests cover how check-reader-contract uses it, including the case it was
    written for: a second invocation re-reading a path from the first.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.alpha = self.root / 'alpha.py'
        self.beta = self.root / 'beta.py'
        for source in (self.alpha, self.beta):
            source.write_text('x = 1\n')
        subagents = self.root / 'session' / 'subagents'
        subagents.mkdir(parents=True)
        self.transcript = subagents / 'agent-w1.jsonl'
        self.state = {'calls': 0, 'paths': {}}

    def declare(self, *paths):
        self.transcript.write_text(json.dumps({'type': 'user', 'message': {
            'role': 'user',
            'content': 'Read %s and report.' % ' and '.join(str(p) for p in paths)}}))

    def pre(self, path, id='r', offset=1, limit=100):
        return hook.transition(self.state, {
            'hook_event_name': 'PreToolUse', 'tool_use_id': id,
            'session_id': 's1', 'agent_id': 'w1',
            'agent_type': 'token-shunt:bulk-reader',
            'transcript_path': str(self.root / 'session.jsonl'),
            'tool_input': {'file_path': str(path), 'offset': offset, 'limit': limit}})

    def test_a_declared_path_is_read(self):
        self.declare(self.alpha, self.beta)
        self.assertIsNone(self.pre(self.alpha))

    def test_a_path_from_an_earlier_invocation_is_refused(self):
        self.declare(self.beta)
        reason = self.pre(self.alpha)
        self.assertIn('This path was not declared', reason)
        self.assertIn(str(self.beta), reason)

    def test_the_refusal_still_spends_the_attempt(self):
        # Refused attempts consume budget everywhere else in this hook; a
        # worker that keeps guessing paths must still run out.
        self.declare(self.beta)
        self.pre(self.alpha)
        self.assertEqual(1, self.state['calls'])

    def test_a_refused_path_leaves_no_cursor_behind(self):
        self.declare(self.beta)
        self.pre(self.alpha)
        self.assertEqual({}, self.state['paths'])

    def test_the_resolved_scope_is_recorded_once_per_invocation(self):
        # What the product read as the declared set cannot be recovered after
        # the run: the files are gone by then (1(b)).
        log = self.root / 'scope.jsonl'
        os.environ['SCOPE_TRIAL_LOG'] = str(log)
        self.addCleanup(os.environ.pop, 'SCOPE_TRIAL_LOG', None)
        self.declare(self.alpha, self.beta)
        self.pre(self.alpha)
        self.pre(self.beta, id='second')
        records = [json.loads(line) for line in log.read_text().splitlines() if line]
        scopes = [r for r in records if r['event'] == 'scope']
        self.assertEqual(1, len(scopes))
        self.assertEqual(sorted(os.path.realpath(p) for p in (self.alpha, self.beta)),
                         sorted(scopes[0]['scope']))
        self.assertEqual(('s1', 'w1'), (scopes[0]['session_id'], scopes[0]['agent_id']))

    def test_a_refusal_is_recorded_with_the_path(self):
        log = self.root / 'scope.jsonl'
        os.environ['SCOPE_TRIAL_LOG'] = str(log)
        self.addCleanup(os.environ.pop, 'SCOPE_TRIAL_LOG', None)
        self.declare(self.beta)
        self.pre(self.alpha)
        refused = [json.loads(line) for line in log.read_text().splitlines()
                   if line and json.loads(line)['event'] == 'refused']
        self.assertEqual(1, len(refused))
        self.assertEqual(os.path.realpath(self.alpha), refused[0]['path'])

    def test_nothing_is_recorded_without_the_environment(self):
        os.environ.pop('SCOPE_TRIAL_LOG', None)
        self.declare(self.beta)
        self.pre(self.alpha)
        self.assertEqual([], list(self.root.glob('*.jsonl')))

    def test_a_failing_log_does_not_change_the_decision(self):
        # The refusal is the product; the record is not.
        with patch('reader_scope.log', side_effect=RuntimeError('disk full')):
            self.declare(self.beta)
            self.assertIn('This path was not declared', self.pre(self.alpha))

    def test_the_scope_is_resolved_once_and_kept(self):
        self.declare(self.alpha)
        self.pre(self.alpha)
        self.assertEqual([os.path.realpath(self.alpha)], self.state['scope'])
        # A later invocation prompt cannot widen a scope already fixed.
        self.declare(self.alpha, self.beta)
        self.assertIsNotNone(self.pre(self.beta, id='second'))

    def test_an_unreadable_transcript_refuses_nothing(self):
        self.assertIsNone(self.pre(self.alpha))
        self.assertEqual([], self.state['scope'])


if __name__ == '__main__':
    unittest.main()
