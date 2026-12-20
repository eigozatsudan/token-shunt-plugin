"""One place that names every unofficial-grade Claude Code CLI field the
hooks lean on, and proves each one's absence changes what the hook decides.

The hooks in `plugin/hooks/` read fields the CLI's hook payload happens to
carry today but never promises to keep: `agent_type`, `agent_id`,
`tool_use_id`, `stop_hook_active`, `session_id`, `transcript_path`,
`background_tasks`, `tool_response.file.{startLine,numLines,totalLines}`,
`tool_input.{subagent_type,prompt,offset,limit}`, and the
`PostToolUseFailure` event name. If a CLI update drops or renames one of
these, the hook that reads it does not crash and does not log anything
distinctive -- it just stops seeing what it was looking for, and (per the
`.get(...)` idiom used everywhere here) treats a missing field exactly like
an absent one. Where that "absent" reading is also the *safe* reading, a
deny silently stops firing. Nothing except a change in the record this test
pins would show that.

This file does not check that a field is *read* (grep already proves that).
It checks that reading it in fact changes today's outcome, by calling the
hook function twice -- once with the field, once with it stripped from the
same otherwise-identical event -- and asserting the two calls disagree.
Where that pair could not be made to disagree (see NotDependencyTests),
the field is named as a finding instead: it is present in the source, but
this hook's current behaviour does not depend on it.

Each test's docstring or comment names the hook function and file so a
failure here reads as "CLI field X disappeared, hook Y degraded" rather
than an opaque assertion failure.
"""
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

HOOKS = Path(__file__).resolve().parents[1] / 'plugin' / 'hooks'
sys.path.insert(0, str(HOOKS))

import delegated_paths as dp   # noqa: E402
import grep_bounds as gb       # noqa: E402
import intake_ledger as il     # noqa: E402
import sendback_stop as ss     # noqa: E402
import worker_launch as wl     # noqa: E402
import worker_resume as wr     # noqa: E402


def load_extensionless(name, filename):
    """Load a hook with no .py extension the way its own tests do.

    Executed from source directly (not through the loader's normal cache
    path) so importing it here cannot leave bytecode inside the
    distributable plugin tree -- same reasoning as
    evals/test_reader_contract.py and evals/test_record_coverage.py.
    """
    path = HOOKS / filename
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    exec(compile(path.read_bytes(), str(path), 'exec'), mod.__dict__)
    return mod


rcm = load_extensionless('cli_contract_reader_contract', 'check-reader-contract')


def without(mapping, *keys):
    """A shallow copy of mapping with the given top-level keys removed."""
    out = dict(mapping)
    for key in keys:
        out.pop(key, None)
    return out


class TopLevelAgentFieldsTests(unittest.TestCase):
    """agent_id / agent_type: which side of the reader contract issued this.

    A named parent can carry agent_type. Our worker names still distinguish
    a worker if the CLI omits its agent_id. Losing both fields makes every
    worker Read look like the parent's own.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name
        self.saved = os.environ.get(il.BUDGET_ENV)
        os.environ[il.BUDGET_ENV] = '100'
        self.addCleanup(self._restore_env)

    def _restore_env(self):
        if self.saved is None:
            os.environ.pop(il.BUDGET_ENV, None)
        else:
            os.environ[il.BUDGET_ENV] = self.saved

    def read_event(self, session, **extra):
        return dict({'hook_event_name': 'PostToolUse', 'tool_name': 'Read',
                     'session_id': session,
                     'tool_input': {'file_path': '/a.py'},
                     'tool_response': {'file': {'content': 'x' * 200}}},
                    **extra)

    def test_a_named_parent_still_uses_the_budget(self):
        event = self.read_event('named', agent_type='reviewer')
        event['tool_response'] = {'file': {'content': 'x' * 101}}
        self.assertEqual(il.charge(event, self.root), 101)
        self.assertIsNotNone(il.deny_reason(event, self.root))
        self.assertIsNone(il.deny_reason(dict(event, agent_id='child'), self.root))

    def test_a_worker_read_identified_by_agent_type_is_not_charged(self):
        charged = il.charge(self.read_event('s-type', agent_type='token-shunt:bulk-reader'), self.root)
        self.assertEqual(0, charged)

    def test_a_worker_read_identified_by_agent_id_is_not_charged(self):
        charged = il.charge(self.read_event('s-id', agent_id='w1'), self.root)
        self.assertEqual(0, charged)

    def test_strip_both_agent_fields_and_the_worker_read_becomes_chargeable(self):
        # This is the failure this test exists to catch: with agent_type and
        # agent_id both gone from the payload, the exact same worker Read
        # that scored 0 above now charges the parent's ledger.
        worker_event = self.read_event('s-stripped', agent_type='token-shunt:bulk-reader')
        stripped = without(worker_event, 'agent_type', 'agent_id')
        self.assertEqual(200, il.charge(stripped, self.root),
                         'intake_ledger no longer distinguishes a worker '
                         'Read from a parent Read: agent_type/agent_id '
                         'must have gone missing from the CLI payload')

    def test_delegated_reads_worker_agent_id_lock_a(self):
        # delegated_paths.deny_reason (plugin/hooks/delegated_paths.py:142):
        # "the worker shares the session; its Read is the delegation
        # working." Losing agent_id makes the worker's own Read of a path
        # it was just handed look like the parent reading around the lock.
        target = Path(self.root) / 'locked.py'
        target.write_text('x = 1\n')
        launch = {'tool_name': 'Agent', 'session_id': 'lockA',
                  'tool_input': {'subagent_type': 'token-shunt:bulk-reader',
                                 'prompt': 'Read %s and report.' % target},
                  'tool_response': {'agentId': 'a1'}}
        dp.record(launch, self.root)
        read_by_worker = {'tool_name': 'Read', 'session_id': 'lockA',
                          'agent_id': 'w1',
                          'tool_input': {'file_path': str(target)}}
        self.assertIsNone(dp.deny_reason(read_by_worker, self.root))
        read_stripped = without(read_by_worker, 'agent_id')
        self.assertIsNotNone(dp.deny_reason(read_stripped, self.root),
                             'delegated_paths no longer knows this Read came '
                             'from the worker it delegated to: agent_id must '
                             'have gone missing from the CLI payload')


class ToolUseIdTests(unittest.TestCase):
    """tool_use_id ties a PreToolUse mark to the matching PostToolUse charge.

    intake_ledger.mark_reader / charge (plugin/hooks/intake_ledger.py:210,
    :230) correlate a Bash call's PreToolUse and PostToolUse by tool_use_id.
    Without it, the PreToolUse mark can never be found again, so the read a
    known-reader Bash command returned goes uncounted forever.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name
        self.saved = os.environ.get(il.BUDGET_ENV)
        os.environ[il.BUDGET_ENV] = '100'
        self.addCleanup(self._restore_env)

    def _restore_env(self):
        if self.saved is None:
            os.environ.pop(il.BUDGET_ENV, None)
        else:
            os.environ[il.BUDGET_ENV] = self.saved

    def test_matching_tool_use_id_lets_the_bash_read_be_charged(self):
        pre = {'hook_event_name': 'PreToolUse', 'tool_name': 'Bash',
               'session_id': 's1', 'tool_use_id': 't1', 'tool_input': {}}
        self.assertTrue(il.mark_reader(pre, self.root))
        post = {'hook_event_name': 'PostToolUse', 'tool_name': 'Bash',
                'session_id': 's1', 'tool_use_id': 't1',
                'tool_response': {'stdout': 'y' * 150}}
        self.assertEqual(150, il.charge(post, self.root))

    def test_missing_tool_use_id_leaves_the_bash_read_uncounted(self):
        pre = without({'hook_event_name': 'PreToolUse', 'tool_name': 'Bash',
                       'session_id': 's2', 'tool_use_id': 't1', 'tool_input': {}},
                      'tool_use_id')
        self.assertFalse(il.mark_reader(pre, self.root))
        post = without({'hook_event_name': 'PostToolUse', 'tool_name': 'Bash',
                        'session_id': 's2', 'tool_use_id': 't1',
                        'tool_response': {'stdout': 'y' * 150}}, 'tool_use_id')
        self.assertEqual(0, il.charge(post, self.root),
                         'a known-reader Bash call is going uncharged: '
                         'tool_use_id must have gone missing from the CLI '
                         'PreToolUse/PostToolUse payloads')


class StopHookActiveTests(unittest.TestCase):
    """stop_hook_active routes a Stop/SubagentStop event to a different
    branch of sendback_stop.decide (plugin/hooks/sendback_stop.py:471-485).

    True means "the CLI already re-invoked this hook for the same stop";
    the hook must not re-block on the same turn, and can at most catch a
    turn that restated lines and then closed on a shorter answer
    (decide_relapse). False takes the ordinary path all the way to a
    line-retention verdict. Losing the field always reads as False, so a
    build that stops sending it turns re-block suppression off silently.
    """

    def make_transcript(self, directory, final_text='confirmed: /a.py — 42'):
        session = Path(directory) / 's.jsonl'
        rows = [{'type': 'assistant',
                'message': {'content': [{'type': 'text', 'text': final_text}]}}]
        session.write_text('\n'.join(json.dumps(r) for r in rows) + '\n')
        return str(session)

    def test_worker_stop_with_stop_hook_active_is_suppressed(self):
        rec, out = ss.decide_worker({
            'hook_event_name': 'SubagentStop', 'agent_type': 'token-shunt:bulk-reader',
            'stop_hook_active': True, 'last_assistant_message': 'confirmed: /a.py — 42'})
        self.assertEqual(ss.SUPPRESSED, rec['outcome'])
        self.assertEqual({}, out)

    def test_same_worker_stop_without_the_field_is_judged_normally(self):
        # Same event, minus stop_hook_active: it now reaches the worker's
        # own report checks instead of being suppressed outright.
        event = without({
            'hook_event_name': 'SubagentStop', 'agent_type': 'token-shunt:bulk-reader',
            'stop_hook_active': True, 'last_assistant_message': 'confirmed: /a.py — 42'},
            'stop_hook_active')
        rec, out = ss.decide_worker(event)
        self.assertNotEqual(ss.SUPPRESSED, rec['outcome'],
                            'sendback_stop can no longer tell a re-invoked '
                            'stop from a fresh one: stop_hook_active must '
                            'have gone missing from the CLI payload')

    def test_parent_stop_true_vs_false_take_different_branches(self):
        with tempfile.TemporaryDirectory() as directory:
            path = self.make_transcript(directory)
            base = {'hook_event_name': 'Stop', 'session_id': 's1',
                    'transcript_path': path,
                    'last_assistant_message': 'confirmed: /a.py — 42'}
            rec_active, _ = ss.decide(dict(base, stop_hook_active=True))
            rec_absent, _ = ss.decide(without(dict(base, stop_hook_active=True),
                                              'stop_hook_active'))
            self.assertEqual(ss.SUPPRESSED, rec_active['outcome'])
            self.assertNotEqual(rec_active['outcome'], rec_absent['outcome'],
                                'a Stop with and without stop_hook_active '
                                'produced the same outcome: the field must '
                                'have gone missing from the CLI payload')


class SessionIdTests(unittest.TestCase):
    """session_id keys every piece of on-disk state the reader-side locks
    keep (intake_ledger, delegated_paths). Without it there is nothing to
    key the ledger by, so `.get('session_id')` returning None makes the
    isinstance(str) guard fail and the read goes uncounted -- exactly like
    an unset budget, but silently.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name
        self.saved = os.environ.get(il.BUDGET_ENV)
        os.environ[il.BUDGET_ENV] = '100'
        self.addCleanup(self._restore_env)

    def _restore_env(self):
        if self.saved is None:
            os.environ.pop(il.BUDGET_ENV, None)
        else:
            os.environ[il.BUDGET_ENV] = self.saved

    def test_a_parent_read_with_session_id_is_charged(self):
        event = {'hook_event_name': 'PostToolUse', 'tool_name': 'Read',
                 'session_id': 's1', 'tool_input': {'file_path': '/a.py'},
                 'tool_response': {'file': {'content': 'x' * 200}}}
        self.assertEqual(200, il.charge(event, self.root))

    def test_the_same_read_without_session_id_is_never_charged(self):
        event = {'hook_event_name': 'PostToolUse', 'tool_name': 'Read',
                 'session_id': 's1', 'tool_input': {'file_path': '/a.py'},
                 'tool_response': {'file': {'content': 'x' * 200}}}
        self.assertEqual(0, il.charge(without(event, 'session_id'), self.root),
                         'intake_ledger.charge charged a read with no '
                         'session_id: session_id must have gone missing '
                         'from the CLI payload')


class TranscriptPathTests(unittest.TestCase):
    """transcript_path is how sendback_stop and worker_resume find the
    session file at all. Without it, sendback_stop.decide falls back to
    NO_BLOCK ("no transcript to read") instead of judging retention, and
    worker_resume.decide can no longer tell a SendMessage target is a
    worker it launched, so the deny it exists to raise never fires.
    """

    def test_sendback_stop_reads_a_present_transcript_path(self):
        with tempfile.TemporaryDirectory() as directory:
            session = Path(directory) / 's.jsonl'
            session.write_text(json.dumps(
                {'type': 'assistant',
                 'message': {'content': [{'type': 'text', 'text': 'final answer'}]}}) + '\n')
            event = {'hook_event_name': 'Stop', 'session_id': 's1',
                     'transcript_path': str(session),
                     'last_assistant_message': 'final answer'}
            rec, _ = ss.decide(event)
            self.assertNotEqual('no transcript to read', rec.get('reason'))

    def test_sendback_stop_without_transcript_path_gives_up_immediately(self):
        event = {'hook_event_name': 'Stop', 'session_id': 's1',
                 'last_assistant_message': 'final answer'}
        rec, out = ss.decide(event)
        self.assertEqual(ss.NO_BLOCK, rec['outcome'])
        self.assertEqual('no transcript to read', rec['reason'])
        self.assertEqual({}, out)

    def test_worker_resume_denies_a_message_to_a_launched_worker(self):
        with tempfile.TemporaryDirectory() as directory:
            session = Path(directory) / 's.jsonl'
            subs = Path(directory) / 's' / 'subagents'
            subs.mkdir(parents=True)
            (subs / 'agent-w1.meta.json').write_text(
                json.dumps({'agentType': 'token-shunt:bulk-reader'}))
            (subs / 'agent-w1.jsonl').write_text('')
            session.write_text('')
            event = {'tool_name': 'SendMessage', 'tool_input': {'to': 'w1'},
                     'transcript_path': str(session)}
            reason = wr.decide(event)
            self.assertIsNotNone(reason)
            self.assertIn('is a token-shunt worker', reason)

    def test_worker_resume_without_transcript_path_denies_nothing(self):
        event = {'tool_name': 'SendMessage', 'tool_input': {'to': 'w1'}}
        self.assertIsNone(wr.decide(event),
                          'worker_resume denied a resume with no '
                          'transcript_path to prove it was a worker: '
                          'transcript_path must have gone missing from '
                          'the CLI payload')


class BackgroundTasksTests(unittest.TestCase):
    """background_tasks tells sendback_stop.in_flight_workers a launched
    worker has not reported back yet (plugin/hooks/sendback_stop.py:108).
    A Stop that fires mid-flight must not be judged as the parent having
    dropped lines that are still in transit; without the field every stop
    looks like the answer is final.
    """

    def base_event(self, directory):
        session = Path(directory) / 's.jsonl'
        session.write_text(json.dumps(
            {'type': 'assistant',
             'message': {'content': [{'type': 'text', 'text': 'final answer'}]}}) + '\n')
        return {'hook_event_name': 'Stop', 'session_id': 's1',
                'transcript_path': str(session),
                'last_assistant_message': 'final answer',
                'background_tasks': [{'type': 'subagent', 'status': 'running',
                                      'id': 'x'}]}

    def test_a_pending_worker_makes_the_stop_early_not_judged(self):
        with tempfile.TemporaryDirectory() as directory:
            rec, out = ss.decide(self.base_event(directory))
            self.assertEqual(ss.EARLY, rec['outcome'])
            self.assertEqual({}, out)

    def test_the_same_stop_without_background_tasks_is_judged_as_final(self):
        with tempfile.TemporaryDirectory() as directory:
            event = without(self.base_event(directory), 'background_tasks')
            rec, out = ss.decide(event)
            self.assertNotEqual(ss.EARLY, rec['outcome'],
                                'a Stop with an in-flight worker was judged '
                                'as a finished answer: background_tasks '
                                'must have gone missing from the CLI '
                                'payload')


class ToolResponseFileFieldsTests(unittest.TestCase):
    """tool_response.file.{startLine,numLines,totalLines}: check-reader-
    contract's only way to learn what a Read actually returned (it must
    not trust the request, only the response -- design section quoted at
    the top of check-reader-contract). Losing any of the three makes the
    hook treat the outstanding Read as unknown-endpoint, which stops the
    worker's read cursor rather than advancing it: a fail-closed
    degeneration, not a silent no-op, but a change from today's behaviour
    all the same, and undetectable except by this kind of test.
    """

    def pre(self, state, id='r', offset=1, limit=259, path='/a'):
        return rcm.transition(state, {'hook_event_name': 'PreToolUse', 'tool_use_id': id,
            'tool_input': {'file_path': path, 'offset': offset, 'limit': limit}})

    def post(self, state, file_body, id='r'):
        return rcm.transition(state, {'hook_event_name': 'PostToolUse', 'tool_use_id': id,
            'tool_response': {'type': 'text', 'file': file_body}})

    def test_a_full_response_advances_the_cursor_for_the_next_read(self):
        state = {'calls': 0, 'paths': {}}
        self.pre(state)
        self.post(state, {'startLine': 1, 'numLines': 175, 'totalLines': 518})
        self.assertIsNone(self.pre(state, id='good', offset=176))

    def test_dropping_startline_stops_the_path_instead_of_advancing(self):
        state = {'calls': 0, 'paths': {}}
        self.pre(state)
        self.post(state, without({'startLine': 1, 'numLines': 175, 'totalLines': 518},
                                 'startLine'))
        reason = self.pre(state, id='next', offset=176)
        self.assertIsNotNone(reason,
                             'check-reader-contract kept advancing the '
                             'cursor with no startLine in the response: '
                             'the field must have gone missing from the '
                             'CLI tool_response')

    def test_dropping_numlines_stops_the_path_instead_of_advancing(self):
        state = {'calls': 0, 'paths': {}}
        self.pre(state)
        self.post(state, without({'startLine': 1, 'numLines': 175, 'totalLines': 518},
                                 'numLines'))
        self.assertIsNotNone(self.pre(state, id='next', offset=176))

    def test_dropping_totallines_stops_the_path_instead_of_advancing(self):
        state = {'calls': 0, 'paths': {}}
        self.pre(state)
        self.post(state, without({'startLine': 1, 'numLines': 175, 'totalLines': 518},
                                 'totalLines'))
        self.assertIsNotNone(self.pre(state, id='next', offset=176))


class ToolInputFieldsTests(unittest.TestCase):
    """subagent_type, prompt, offset, limit inside tool_input.

    subagent_type is how worker_launch (plugin/hooks/worker_launch.py:60)
    and delegated_paths.record (plugin/hooks/delegated_paths.py:111) decide
    whether an Agent/Task call is one of the two token-shunt workers at
    all; prompt is delegated_paths' only source of the paths it locks;
    offset+limit together are what intake_ledger.deny_reason
    (plugin/hooks/intake_ledger.py:270) reads to tell a targeted Read
    (charged, never denied) from a full one (deniable once over budget).
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name

    def test_worker_launch_reminds_a_bulk_reader_launch(self):
        note = wl.decide({'tool_name': 'Agent',
                          'tool_input': {'subagent_type': 'token-shunt:bulk-reader'},
                          'tool_response': {}})
        self.assertIsNotNone(note)

    def test_without_subagent_type_worker_launch_says_nothing(self):
        note = wl.decide({'tool_name': 'Agent', 'tool_input': {},
                          'tool_response': {}})
        self.assertIsNone(note,
                          'worker_launch reminded a launch with no '
                          'subagent_type at all: the field must have gone '
                          'missing from the CLI tool_input')

    def test_delegated_paths_locks_paths_named_in_the_prompt(self):
        target = Path(self.root) / 'f.py'
        target.write_text('x')
        launch = {'tool_name': 'Agent', 'session_id': 's1',
                  'tool_input': {'subagent_type': 'token-shunt:bulk-reader',
                                 'prompt': 'Read %s and report.' % target},
                  'tool_response': {'agentId': 'a1'}}
        self.assertEqual({str(target.resolve())}, dp.record(launch, self.root))

    def test_without_prompt_delegated_paths_locks_nothing(self):
        target = Path(self.root) / 'f.py'
        target.write_text('x')
        launch = {'tool_name': 'Agent', 'session_id': 's2',
                  'tool_input': {'subagent_type': 'token-shunt:bulk-reader'},
                  'tool_response': {'agentId': 'a1'}}
        self.assertEqual(set(), dp.record(launch, self.root),
                         'delegated_paths locked a path with no prompt to '
                         'read it from: the field must have gone missing '
                         'from the CLI tool_input')

    def test_without_subagent_type_delegated_paths_locks_nothing(self):
        target = Path(self.root) / 'g.py'
        target.write_text('x')
        launch = {'tool_name': 'Agent', 'session_id': 's3',
                  'tool_input': {'prompt': 'Read %s and report.' % target},
                  'tool_response': {'agentId': 'a1'}}
        self.assertEqual(set(), dp.record(launch, self.root))

    def _budget_env(self):
        saved = os.environ.get(il.BUDGET_ENV)
        os.environ[il.BUDGET_ENV] = '10'
        self.addCleanup(lambda: (os.environ.pop(il.BUDGET_ENV, None) if saved is None
                                 else os.environ.__setitem__(il.BUDGET_ENV, saved)))

    def test_a_targeted_read_offset_and_limit_is_charged_but_never_denied(self):
        self._budget_env()
        charge_event = {'hook_event_name': 'PostToolUse', 'tool_name': 'Read',
                        'session_id': 's4', 'tool_input': {'file_path': '/a.py'},
                        'tool_response': {'file': {'content': 'x' * 50}}}
        il.charge(charge_event, self.root)
        targeted = {'tool_name': 'Read', 'session_id': 's4',
                    'tool_input': {'file_path': '/b.py', 'offset': 1, 'limit': 5}}
        self.assertIsNone(il.deny_reason(targeted, self.root))

    def test_the_same_read_missing_offset_is_denied_once_over_budget(self):
        self._budget_env()
        charge_event = {'hook_event_name': 'PostToolUse', 'tool_name': 'Read',
                        'session_id': 's5', 'tool_input': {'file_path': '/a.py'},
                        'tool_response': {'file': {'content': 'x' * 50}}}
        il.charge(charge_event, self.root)
        without_offset = {'tool_name': 'Read', 'session_id': 's5',
                          'tool_input': {'file_path': '/b.py', 'limit': 5}}
        self.assertIsNotNone(il.deny_reason(without_offset, self.root),
                             'a Read missing offset was still let through '
                             'unbudgeted: offset must have gone missing '
                             'from the CLI tool_input')

    def test_the_same_read_missing_limit_is_denied_once_over_budget(self):
        self._budget_env()
        charge_event = {'hook_event_name': 'PostToolUse', 'tool_name': 'Read',
                        'session_id': 's6', 'tool_input': {'file_path': '/a.py'},
                        'tool_response': {'file': {'content': 'x' * 50}}}
        il.charge(charge_event, self.root)
        without_limit = {'tool_name': 'Read', 'session_id': 's6',
                         'tool_input': {'file_path': '/b.py', 'offset': 1}}
        self.assertIsNotNone(il.deny_reason(without_limit, self.root),
                             'a Read missing limit was still let through '
                             'unbudgeted: limit must have gone missing '
                             'from the CLI tool_input')


class PostToolUseFailureTests(unittest.TestCase):
    """The event name 'PostToolUseFailure' itself: intake_ledger.charge
    (plugin/hooks/intake_ledger.py:194) uses it to recognise a Read that
    never returned a body, and skips charging. If the CLI ever renamed
    this event (or stopped sending hook_event_name on it), a failed Read
    would be charged as if its content had arrived.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name
        self.saved = os.environ.get(il.BUDGET_ENV)
        os.environ[il.BUDGET_ENV] = '100'
        self.addCleanup(self._restore_env)

    def _restore_env(self):
        if self.saved is None:
            os.environ.pop(il.BUDGET_ENV, None)
        else:
            os.environ[il.BUDGET_ENV] = self.saved

    def test_a_postusefailure_event_is_never_charged(self):
        event = {'hook_event_name': 'PostToolUseFailure', 'tool_name': 'Read',
                 'session_id': 's1', 'tool_input': {'file_path': '/a.py'},
                 'tool_response': {'file': {'content': 'x' * 200}}}
        self.assertEqual(0, il.charge(event, self.root))

    def test_the_same_body_as_an_ordinary_posttooluse_is_charged(self):
        event = {'hook_event_name': 'PostToolUse', 'tool_name': 'Read',
                 'session_id': 's1', 'tool_input': {'file_path': '/a.py'},
                 'tool_response': {'file': {'content': 'x' * 200}}}
        self.assertEqual(200, il.charge(event, self.root),
                         'a body that scored 0 bytes as PostToolUseFailure '
                         'scored 0 here too: the two events must have '
                         'become indistinguishable to intake_ledger')


class AgentTypeWordingOnlyTests(unittest.TestCase):
    """grep_bounds reads agent_type too (plugin/hooks/grep_bounds.py:292),
    but only to choose which of two refusal messages to print. Confirmed
    here on purpose: dropping agent_type does NOT change whether this hook
    denies, so grep_bounds is not this file's witness for agent_type
    (intake_ledger and delegated_paths are, above). Recorded as a finding,
    not folded into the pass/fail claim above it.
    """

    def test_agent_type_changes_grep_bounds_wording_not_its_verdict(self):
        with tempfile.TemporaryDirectory() as directory:
            big = Path(directory) / 'big.txt'
            big.write_text('x' * 20000)
            base = {'tool_name': 'Grep',
                   'tool_input': {'path': str(big), 'output_mode': 'content'}}
            writer_msg = gb.decide(dict(base, agent_type=gb.CODE_WRITER), gb.new_state())
            reader_msg = gb.decide(base, gb.new_state())
            self.assertIsNotNone(writer_msg)
            self.assertIsNotNone(reader_msg)
            self.assertNotEqual(writer_msg, reader_msg)


class NotDependencyTests(unittest.TestCase):
    """Fields the task's checklist names that plugin/hooks does not, in
    fact, depend on today. Grepped, not assumed -- see the commands in each
    docstring. Recorded here instead of silently left off the field list.
    """

    def test_parent_tool_use_id_is_not_read_by_any_hook(self):
        # `grep -rn parent_tool_use_id plugin/hooks/*.py` finds exactly one
        # hit, and it is prose in sendback_session.py's own module
        # docstring stating the OPPOSITE of a dependency: "a real session
        # ... carries no ... parent_tool_use_id" (that field belongs to the
        # evals/compare/ scorer's stream-json shape, a different input
        # entirely, not to any real Stop/PreToolUse/PostToolUse payload a
        # hook receives). No hook reads event.get('parent_tool_use_id')
        # anywhere, so there is no pair of calls that could disagree.
        access = ('.get(', '["', "['")
        for py in HOOKS.glob('*.py'):
            for i, line in enumerate(py.read_text().splitlines(), 1):
                if 'parent_tool_use_id' in line and any(a in line for a in access):
                    self.fail('%s:%d now has live code accessing '
                             'parent_tool_use_id -- this finding is stale, '
                             'give it a real witness test' % (py.name, i))

    def test_sendback_retention_only_mentions_stop_hook_active_in_prose(self):
        # sendback_retention.py's one grep hit for stop_hook_active is a
        # comment ("...the loop that `stop_hook_active` exists to stop"),
        # not code -- the module never reads event.get('stop_hook_active')
        # itself. Its actual dependents are sendback_stop.decide and
        # decide_worker, covered in StopHookActiveTests above.
        source = (HOOKS / 'sendback_retention.py').read_text()
        for i, line in enumerate(source.splitlines(), 1):
            if 'stop_hook_active' in line:
                self.assertTrue(line.strip().startswith('#') or 'it again is the loop' in line,
                                'sendback_retention.py:%d reads '
                                'stop_hook_active as code now -- this '
                                'finding is stale, give it a real witness '
                                'test' % i)


if __name__ == '__main__':
    unittest.main()
