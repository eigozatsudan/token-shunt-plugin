"""The trial Stop hook, on synthetic sessions.

What is pinned here is the spec's three tightened definitions: the hook
blocks only where the parent can actually be judged; declining to
re-block on `stop_hook_active` is recorded as suppression and never as the
CLI's cap; and resumption needs a new parent reply or tool call, with
transcript lines carried as auxiliary information only.
"""
import io
import json
import os
import shutil
import sys
import tempfile
import unittest

# The hook ships with the plugin, so the tests reach into
# `plugin/hooks/` rather than keeping a second copy here.
sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__)))), 'plugin', 'hooks'))

import sendback_stop as sh
import test_session_extract as ts

class HookFixture(ts.SessionFixture):
    def setUp(self):
        # A real file on disk: the checks resolve citations against the
        # filesystem, and a path that does not resolve is undetermined
        # rather than a violation.
        super().setUp()
        self.src = os.path.join(self.dir, 'user.rb')
        with open(self.src, 'w', encoding='utf-8') as fh:
            fh.write('class User < ApplicationRecord\n')
        self.line = ('confirmed: %s — class User < ApplicationRecord'
                     % self.src)

    def event(self, **kw):
        # A real Stop carries the text the turn is ending on, so the
        # fixture does too. `last_assistant_message=None` drops it, which
        # is what an older CLI or a turn ending on a tool result looks like.
        ev = {'hook_event_name': 'Stop', 'session_id': 's1',
              'transcript_path': self.session, 'stop_hook_active': False,
              'last_assistant_message': getattr(self, 'answer', None)}
        ev.update(kw)
        if ev.get('last_assistant_message') is None:
            ev.pop('last_assistant_message', None)
        return ev

    def run_hook(self, event=None):
        out = io.StringIO()
        sh.main(io.StringIO(json.dumps(event or self.event())), out)
        # A hook with nothing to say writes nothing.
        return json.loads(out.getvalue() or '{}')

    def session_with(self, final, worker=None):
        worker = self.line if worker is None else worker
        self.answer = final
        rows = [ts.prompt(), ts.assistant(ts.tool_use()), ts.tool_result(),
                ts.note(result=worker), ts.assistant(ts.text(final))]
        return self.write(rows, worker=worker)


class DecisionTests(HookFixture):
    def test_followup_without_a_reader_does_not_owe_earlier_lines(self):
        self.session_with(self.line)
        with open(self.session, 'a', encoding='utf-8') as fh:
            fh.write(json.dumps(ts.prompt('What is 2 + 2?')) + '\n')
        for active in (False, True):
            with self.subTest(stop_hook_active=active):
                out = self.run_hook(self.event(last_assistant_message='4',
                                               stop_hook_active=active))
                self.assertEqual(out, {})

    def test_followup_owes_only_its_own_launch_even_with_a_late_notification(self):
        self.session_with(self.line)
        line = 'confirmed: %s — a different fact' % self.src
        launch = 'second_call'
        rows = [ts.prompt([ts.text('Second question')]),
                ts.assistant(ts.tool_use(tid=launch, inp={'subagent_type': sh.WORKER_AGENT})),
                ts.tool_result(tid=launch),
                ts.note(agent_id='second', tool_use=launch, result=line),
                ts.note(result=self.line), dict(ts.prompt('hook feedback'), isMeta=True)]
        with open(self.session, 'a', encoding='utf-8') as fh:
            for row in rows:
                fh.write(json.dumps(row) + '\n')
        out = self.run_hook(self.event(last_assistant_message='Done.'))
        self.assertEqual(out['decision'], 'block')
        self.assertIn(line, out['reason'])
        self.assertNotIn(self.line, out['reason'])
        self.assertEqual(self.run_hook(self.event(last_assistant_message=line)), {})

    def test_a_dropped_line_is_sent_back_verbatim(self):
        self.session_with('Here is a summary with no citations.')
        rec, out = sh.decide(self.event())
        self.assertEqual(rec['outcome'], sh.BLOCKED)
        self.assertEqual(out['decision'], 'block')
        self.assertIn(self.line, out['reason'])
        self.assertEqual(rec['lost_lines'], 1)

    def test_a_retained_line_is_not_sent_back(self):
        self.session_with('Findings.\n' + self.line)
        rec, out = sh.decide(self.event())
        self.assertEqual(rec['outcome'], sh.NO_BLOCK)
        self.assertEqual(out, {})

    def test_unobtainable_worker_output_is_never_sent_back(self):
        # Undetermined is not a parent violation; blocking here would
        # break an answer that may well be correct.
        self.write([ts.prompt(), ts.assistant(ts.tool_use()), ts.tool_result(),
                    ts.note(result='something else entirely'),
                    ts.assistant(ts.text('Summary.'))])
        rec, out = sh.decide(self.event())
        self.assertEqual(rec['outcome'], sh.NO_BLOCK)
        self.assertIn('unobtainable', rec['reason'])
        self.assertEqual(out, {})

    def test_a_worker_side_failure_is_never_sent_back(self):
        self.session_with('Summary.', worker='status: complete')
        rec, out = sh.decide(self.event())
        self.assertEqual(rec['outcome'], sh.NO_BLOCK)
        self.assertIn('worker side', rec['reason'])

    def test_an_unidentifiable_final_answer_is_never_sent_back(self):
        self.write([ts.prompt(), ts.assistant(ts.tool_use()), ts.tool_result()],
                   worker=self.line)
        rec, out = sh.decide(self.event())
        self.assertEqual(rec['outcome'], sh.NO_BLOCK)
        self.assertIn('final answer', rec['reason'])

    def test_stop_hook_active_records_suppression_not_a_cap(self):
        # Suppression stays the hook's own decision and is never recorded
        # as the CLI's cap. The transcript is now read once, for the single
        # relapse question below; a turn that never restated the lines is
        # still suppressed.
        self.session_with('Summary.')
        rec, out = sh.decide(self.event(stop_hook_active=True))
        self.assertEqual(rec['outcome'], sh.SUPPRESSED)
        self.assertNotIn('cap', json.dumps(rec))
        self.assertEqual(out, {})


class ResumptionTests(HookFixture):
    def test_a_new_parent_reply_is_a_resumption(self):
        rows = [ts.prompt(), ts.assistant(ts.text('First answer.'))]
        base = sh.parent_progress(rows)
        after = rows + [ts.assistant(ts.text('Corrected answer.\n' + self.line))]
        got = sh.resumption(base, after)
        self.assertEqual(got['status'], 'resumed')
        self.assertEqual(got['cause'], '')

    def test_a_new_parent_tool_call_is_a_resumption(self):
        rows = [ts.prompt(), ts.assistant(ts.text('First answer.'))]
        base = sh.parent_progress(rows)
        got = sh.resumption(base, rows + [ts.assistant(ts.tool_use())])
        self.assertEqual(got['status'], 'resumed')

    def test_appended_notifications_alone_are_not_a_resumption(self):
        # The line count grows, the parent said nothing. Lines must not
        # decide this.
        rows = [ts.prompt(), ts.assistant(ts.text('First answer.'))]
        base = sh.parent_progress(rows)
        got = sh.resumption(base, rows + [ts.note(), ts.note()])
        self.assertEqual(got['status'], 'not_resumed')
        self.assertEqual(got['line_growth'], 2)

    def test_a_parent_that_did_not_resume_leaves_the_cause_open(self):
        # Not "the block was discarded": the transcript cannot tell that
        # apart from any other reason the parent stayed silent.
        rows = [ts.prompt(), ts.assistant(ts.text('First answer.'))]
        got = sh.resumption(sh.parent_progress(rows), rows)
        self.assertEqual(got['status'], 'not_resumed')
        self.assertEqual(got['cause'], 'cause_unknown')

    def test_worker_replies_are_not_the_parent_acting(self):
        rows = [ts.prompt(), ts.assistant(ts.text('First answer.'))]
        base = sh.parent_progress(rows)
        side = dict(ts.assistant(ts.text('worker text')), isSidechain=True)
        self.assertEqual(sh.resumption(base, rows + [side])['status'],
                         'not_resumed')


class LoggingTests(HookFixture):
    def test_every_invocation_appends_one_record(self):
        self.session_with('Summary.')
        log_path = os.path.join(self.dir, 'trial.jsonl')
        os.environ[sh.LOG_ENV] = log_path
        self.addCleanup(os.environ.pop, sh.LOG_ENV, None)
        self.run_hook()
        self.run_hook(self.event(stop_hook_active=True))
        with open(log_path, encoding='utf-8') as fh:
            recs = [json.loads(l) for l in fh]
        self.assertEqual(len(recs), 2)
        self.assertEqual(recs[1]['outcome'], sh.SUPPRESSED)

    def test_an_unreadable_transcript_does_not_fail_the_turn(self):
        self.session_with('Summary.')
        self.assertEqual(self.run_hook(self.event(transcript_path='/nope')), {})

    def test_unparsable_input_does_not_fail_the_turn(self):
        out = io.StringIO()
        rc = sh.main(io.StringIO('not json'), out)
        self.assertEqual(rc, 0)
        self.assertEqual(out.getvalue(), '')

    def test_a_block_is_the_only_thing_written_to_stdout(self):
        self.session_with('Here is a summary with no citations.')
        self.assertEqual(self.run_hook()['decision'], 'block')
        self.session_with('Findings.\n' + self.line)
        out = io.StringIO()
        sh.main(io.StringIO(json.dumps(self.event())), out)
        self.assertEqual(out.getvalue(), '')


class StopInputTests(HookFixture):
    """The input path the trial exposed: the answer arrives in the event.

    `reviews/sendback-trial-2026-09-15.md` measured 0 blocks in 6 runs
    because the message ending the turn is not in the session file when the
    Stop hook runs. The CLI hands it over as `last_assistant_message`; these
    tests pin how it is used and when it is refused.
    """
    def test_the_event_supplies_the_answer_the_transcript_lacks(self):
        # Exactly the trial's shape: the parent's reply is missing from the
        # file, and the answer dropped the worker's line.
        self.write([ts.prompt(), ts.assistant(ts.tool_use()), ts.tool_result(),
                    ts.note(result=self.line)], worker=self.line)
        rec, out = sh.decide(self.event(
            last_assistant_message='Here is a summary with no citations.'))
        self.assertEqual(rec['outcome'], sh.BLOCKED)
        self.assertEqual(rec['final_source'], 'last_assistant_message')
        self.assertIn(self.line, out['reason'])

    def test_a_retained_line_in_the_event_is_not_sent_back(self):
        self.write([ts.prompt(), ts.assistant(ts.tool_use()), ts.tool_result(),
                    ts.note(result=self.line)], worker=self.line)
        rec, out = sh.decide(self.event(
            last_assistant_message='Findings.\n' + self.line))
        self.assertEqual(rec['outcome'], sh.NO_BLOCK)
        self.assertEqual(out, {})

    def test_text_repeated_from_an_earlier_turn_is_refused(self):
        # The CLI hands over the last assistant message, which need not be a
        # turn-ending one. Judging the parent against its own earlier
        # narration would invent a violation.
        narration = 'The worker is reading the files now.'
        self.write([ts.prompt(), ts.assistant(ts.text(narration)),
                    ts.assistant(ts.tool_use()), ts.tool_result(),
                    ts.note(result=self.line)], worker=self.line)
        rec, out = sh.decide(self.event(last_assistant_message=narration))
        self.assertEqual(rec['outcome'], sh.NO_BLOCK)
        self.assertIn('repeats earlier narration', rec['reason'])
        self.assertEqual(out, {})

    def test_a_transcript_sourced_answer_is_recorded_but_not_blocked(self):
        # Without the field there is no text for THIS turn: the session
        # file still ends on the previous one. The violation is recorded
        # -- it is what offline analysis reads -- but nothing is sent back.
        self.session_with('Summary with no citations.')
        rec, out = sh.decide(self.event(last_assistant_message=None))
        self.assertEqual(rec['final_source'], 'transcript')
        self.assertEqual(rec['checks']['line_retention'], 'violation')
        self.assertEqual(rec['outcome'], sh.NO_BLOCK)
        self.assertIn('from the transcript', rec['reason'])
        self.assertEqual(out, {})


class VersionTests(HookFixture):
    """The CLI build is recorded, never inferred (decision §3 item 3)."""

    def write_versioned(self, version):
        rows = [ts.prompt(), ts.assistant(ts.tool_use()), ts.tool_result(),
                ts.note(result=self.line),
                ts.assistant(ts.text('Summary with no citations.'))]
        for row in rows:
            if row.get('type') in ('assistant', 'user') and version:
                row['version'] = version
        self.answer = 'Summary with no citations.'
        return self.write(rows, worker=self.line)

    def test_the_build_that_wrote_the_session_is_recorded(self):
        self.write_versioned('2.1.272')
        rec, _ = sh.decide(self.event())
        self.assertEqual(rec['cli_version'], '2.1.272')
        self.assertFalse(rec['below_version_floor'])
        self.assertEqual(rec['outcome'], sh.BLOCKED)

    def test_a_build_below_the_floor_is_flagged(self):
        self.write_versioned('2.1.268')
        rec, _ = sh.decide(self.event())
        self.assertTrue(rec['below_version_floor'])

    def test_an_unknown_build_is_not_called_old(self):
        # No version in the rows is not evidence of an old CLI, and the
        # field the hook actually depends on is present either way.
        self.write_versioned(None)
        rec, _ = sh.decide(self.event())
        self.assertIsNone(rec['cli_version'])
        self.assertFalse(rec['below_version_floor'])
        self.assertEqual(rec['outcome'], sh.BLOCKED)

    def test_unparsable_version_strings(self):
        for raw in (None, '', '2.1', 'dev', '2.1.x', 2):
            with self.subTest(raw=raw):
                self.assertIsNone(sh.parse_version(raw))
        self.assertEqual(sh.parse_version('2.1.272'), (2, 1, 272))
        self.assertGreaterEqual(sh.parse_version('2.1.269'), sh.VERSION_FLOOR)


class EarlyStopTests(HookFixture):
    def task(self, status='running', kind='subagent'):
        return {'id': 'task_1', 'type': kind, 'status': status,
                'description': 'reading files', 'agent_type':
                'token-shunt:bulk-reader'}

    def test_a_stop_while_the_worker_runs_is_recorded_apart(self):
        # Three of the trial's six runs stopped before the worker reported.
        # Nothing it has not delivered yet is the parent's omission.
        self.write([ts.prompt(), ts.assistant(ts.tool_use()), ts.tool_result()],
                   worker=self.line)
        rec, out = sh.decide(self.event(background_tasks=[self.task()],
                                        last_assistant_message='Waiting.'))
        self.assertEqual(rec['outcome'], sh.EARLY)
        self.assertEqual(out, {})
        self.assertNotIn('checks', rec)

    def test_a_finished_worker_task_does_not_hold_the_check_back(self):
        self.write([ts.prompt(), ts.assistant(ts.tool_use()), ts.tool_result(),
                    ts.note(result=self.line)], worker=self.line)
        rec, _ = sh.decide(self.event(
            background_tasks=[self.task(status='completed')],
            last_assistant_message='Summary.'))
        self.assertEqual(rec['outcome'], sh.BLOCKED)

    def test_other_background_work_is_not_a_worker(self):
        self.write([ts.prompt(), ts.assistant(ts.tool_use()), ts.tool_result(),
                    ts.note(result=self.line)], worker=self.line)
        rec, _ = sh.decide(self.event(
            background_tasks=[self.task(kind='shell')],
            last_assistant_message='Summary.'))
        self.assertEqual(rec['outcome'], sh.BLOCKED)


class EventKindTests(HookFixture):
    def test_a_subagent_stop_is_not_judged_as_the_parent(self):
        # The CLI converts a Stop hook to SubagentStop for a worker. That
        # event carries the WORKER's last message, which the parent
        # contract has nothing to say about.
        self.session_with('Summary with no citations.')
        rec, out = sh.decide(self.event(hook_event_name='SubagentStop',
                                        agent_id=ts.AGENT,
                                        agent_type='some-other:agent',
                                        last_assistant_message='Summary.'))
        self.assertEqual(rec['outcome'], sh.NO_BLOCK)
        self.assertEqual(rec['reason'], 'not a bulk-reader worker')
        self.assertNotIn('line_retention', rec.get('checks') or {})
        self.assertEqual(out, {})


class SizeTests(HookFixture):
    """The cap bounds the work a turn end pays for (decision §3 item 2)."""

    def test_an_oversized_session_leaves_the_parent_alone(self):
        self.session_with('Here is a summary with no citations.')
        os.environ[sh.SIZE_ENV] = '10'
        self.addCleanup(os.environ.pop, sh.SIZE_ENV, None)
        rec, out = sh.decide(self.event())
        # Same session that blocks under the default cap.
        self.assertEqual(rec['outcome'], sh.TOO_LARGE)
        self.assertGreater(rec['size'], rec['cap'])
        self.assertEqual(out, {})

    def test_the_default_cap_is_used_for_an_unusable_setting(self):
        for raw in ('', 'plenty', '0', '-1'):
            with self.subTest(raw=raw):
                os.environ[sh.SIZE_ENV] = raw
                self.addCleanup(os.environ.pop, sh.SIZE_ENV, None)
                self.assertEqual(sh.max_bytes(), sh.DEFAULT_MAX_BYTES)

    def test_an_oversized_worker_transcript_is_undetermined(self):
        # One copy of the worker's answer is unreadable, so the two cannot
        # be compared -- which is not evidence the parent dropped anything.
        self.session_with('Here is a summary with no citations.')
        sub = os.path.join(self.dir, 'sess', 'subagents')
        big = os.path.join(sub, 'agent-%s.jsonl' % ts.AGENT)
        with open(big, 'a', encoding='utf-8') as fh:
            fh.write(json.dumps(ts.assistant(ts.text('x' * 4096))) + '\n')
        os.environ[sh.SIZE_ENV] = str(os.path.getsize(self.session) + 1)
        self.addCleanup(os.environ.pop, sh.SIZE_ENV, None)
        rec, out = sh.decide(self.event())
        self.assertEqual(rec['outcome'], sh.NO_BLOCK)
        self.assertIn('unobtainable', rec['reason'])
        self.assertEqual(out, {})


class SingleParseTests(HookFixture):
    """The session file is read once per invocation, block path included."""

    def counted(self):
        reads = []
        real = sh.se.read_jsonl

        def spy(path, max_bytes=None):
            reads.append(path)
            return real(path, max_bytes)

        sh.se.read_jsonl = spy
        self.addCleanup(setattr, sh.se, 'read_jsonl', real)
        return reads

    def test_a_block_reads_the_session_once(self):
        self.session_with('Here is a summary with no citations.')
        reads = self.counted()
        rec, _ = sh.decide(self.event())
        self.assertEqual(rec['outcome'], sh.BLOCKED)
        self.assertEqual(reads.count(self.session), 1)

    def test_the_baseline_comes_from_that_one_parse(self):
        self.session_with('Here is a summary with no citations.')
        rec, _ = sh.decide(self.event())
        self.assertEqual(rec['baseline'],
                         sh.parent_progress(sh.se.read_jsonl(self.session)))

    def test_a_no_block_reads_the_session_once(self):
        self.session_with('Findings.\n' + self.line)
        reads = self.counted()
        rec, _ = sh.decide(self.event())
        self.assertEqual(rec['outcome'], sh.NO_BLOCK)
        self.assertEqual(reads.count(self.session), 1)


class SwitchTests(HookFixture):
    """The eval baseline can exclude the send-back (decision §3.4)."""

    def off(self, value='off'):
        os.environ[sh.SWITCH_ENV] = value
        self.addCleanup(os.environ.pop, sh.SWITCH_ENV, None)

    def test_off_leaves_a_violation_alone(self):
        self.session_with('Here is a summary with no citations.')
        self.off()
        rec, out = sh.decide(self.event())
        self.assertEqual(rec['outcome'], sh.DISABLED)
        self.assertEqual(out, {})
        # Nothing was read: the switch costs a process start, not a parse.
        self.assertNotIn('checks', rec)

    def test_on_by_default_and_for_any_other_value(self):
        self.session_with('Here is a summary with no citations.')
        for value in (None, 'on', '1', 'true', ''):
            with self.subTest(value=value):
                if value is None:
                    os.environ.pop(sh.SWITCH_ENV, None)
                else:
                    self.off(value)
                rec, out = sh.decide(self.event())
                self.assertEqual(rec['outcome'], sh.BLOCKED)
                self.assertEqual(out['decision'], 'block')

    def test_the_off_spellings(self):
        self.session_with('Here is a summary with no citations.')
        for value in ('off', 'OFF', '0', 'false', 'No', ' off '):
            with self.subTest(value=value):
                self.off(value)
                rec, _ = sh.decide(self.event())
                self.assertEqual(rec['outcome'], sh.DISABLED)



class WorkerTests(HookFixture):
    """The reader worker's own report (the 79 worker-side losses)."""

    def worker_event(self, said, agent_type=sh.WORKER_AGENT, **kw):
        ev = {'hook_event_name': 'SubagentStop', 'session_id': 's1',
              'agent_id': ts.AGENT, 'agent_type': agent_type,
              'transcript_path': self.session, 'stop_hook_active': False}
        if said is not None:
            ev['last_assistant_message'] = said
        ev.update(kw)
        return ev

    def test_handback_checks_message_once_and_skips_only_after_delivery(self):
        old = os.environ.get('TMPDIR')
        os.environ['TMPDIR'] = self.dir
        if old is None:
            self.addCleanup(os.environ.pop, 'TMPDIR')
        else:
            self.addCleanup(os.environ.__setitem__, 'TMPDIR', old)
        event = self.worker_event('Done.', hook_event_name='PreToolUse',
                                  tool_name='SubagentHandback', tool_input={'message': 'Prose.'})
        self.assertEqual(self.run_hook(event)['hookSpecificOutput']['permissionDecision'], 'deny')
        self.assertEqual(self.run_hook(event), {})
        self.assertEqual(self.run_hook(self.worker_event('Done.'))['decision'], 'block')
        self.assertEqual(self.run_hook(dict(event, hook_event_name='PostToolUse')), {})
        self.assertEqual(self.run_hook(self.worker_event('Done.')), {})
        self.assertEqual(self.run_hook(self.worker_event('Done.', agent_id='other'))['decision'], 'block')

    def test_handback_transcript_uses_only_successful_report(self):
        report = {'type': 'tool_use', 'name': 'SubagentHandback', 'id': 'return',
                  'input': {'message': self.line}}
        for failed in (True, False):
            result = {'type': 'tool_result', 'tool_use_id': 'return', 'is_error': failed}
            with open(self.session, 'w') as f:
                for row in [ts.assistant(report), {'type': 'user', 'message': {'content': [result]}},
                            ts.assistant(ts.text('Done.'))]:
                    print(json.dumps(row), file=f)
            self.assertEqual(sh.se.worker_final_text(self.session), 'Done.' if failed else self.line)

    def test_a_report_with_no_confirmed_item_is_sent_back(self):
        rec, out = sh.decide(self.worker_event(
            'I read the three files and they define the user model.'))
        self.assertEqual(rec['outcome'], sh.BLOCKED)
        self.assertIn('no confirmed item', rec['reason'])
        self.assertIn('confirmed: <absolute path>', out['reason'])

    def test_items_without_a_usable_path_are_sent_back_with_the_lines(self):
        rec, out = sh.decide(self.worker_event(
            'confirmed: user.rb — class User < ApplicationRecord'))
        self.assertEqual(rec['outcome'], sh.BLOCKED)
        self.assertIn('absolute path', out['reason'])
        self.assertIn('user.rb', out['reason'])
        self.assertEqual(rec['unusable'], 1)

    def test_a_value_shorter_than_its_own_declaration_is_sent_back(self):
        # The worker declares how long the value is and then copies it
        # short: wrong on its own terms, with no reference to the file
        # (reviews/a-suite-failures-9346d19-2026-09-16.md section 2).
        rec, out = sh.decide(self.worker_event(
            '%s\nconfirmed: %s — payload_sha (64 chars): sha256:%s'
            % (self.line, self.src, '6' * 61)))
        self.assertEqual(rec['outcome'], sh.BLOCKED)
        self.assertEqual(rec['checks']['declared_lengths'], 'violation')
        self.assertIn('64', out['reason'])
        self.assertIn('character', out['reason'])

    def test_a_value_matching_its_declaration_is_left_alone(self):
        rec, out = sh.decide(self.worker_event(
            '%s\nconfirmed: %s — payload_sha (64 chars): sha256:%s'
            % (self.line, self.src, '6' * 64)))
        self.assertEqual(rec['outcome'], sh.NO_BLOCK)
        self.assertEqual(rec['checks']['declared_lengths'], 'ok')
        self.assertEqual(out, {})

    def test_a_report_declaring_no_length_is_judged_as_before(self):
        # The check only reads what the worker asserted, so reports in the
        # older form keep the block rate the fixed-N probe measured.
        rec, out = sh.decide(self.worker_event(self.line))
        self.assertEqual(rec['outcome'], sh.NO_BLOCK)
        self.assertEqual(rec['checks']['declared_lengths'], 'undetermined')

    def test_a_contracted_report_is_left_alone(self):
        rec, out = sh.decide(self.worker_event(self.line))
        self.assertEqual(rec['outcome'], sh.NO_BLOCK)
        self.assertEqual(rec['checks']['child_items'], 'ok')
        self.assertEqual(out, {})

    def test_a_vanished_file_is_undetermined_not_a_violation(self):
        # The eval corpus is full of these: the run's temp tree is gone.
        # Blaming the worker for it would send back a correct report.
        rec, out = sh.decide(self.worker_event(
            'confirmed: /gone/user.rb — class User < ApplicationRecord'))
        self.assertEqual(rec['outcome'], sh.NO_BLOCK)
        self.assertEqual(rec['checks']['child_items'], 'undetermined')
        self.assertEqual(out, {})

    def test_an_honest_unconfirmed_report_is_left_alone(self):
        # The worker could not read the line and said so in the contracted
        # form. A send-back here would be asking it to invent a citation.
        rec, out = sh.decide(self.worker_event(
            'unconfirmed: /srv/one.json — payload_sha; the single line '
            'exceeds the read limit'))
        self.assertEqual(rec['outcome'], sh.NO_BLOCK)
        self.assertEqual(rec['unconfirmed'], 1)
        self.assertIn('only unconfirmed', rec['reason'])
        self.assertEqual(out, {})

    def test_a_placeholder_head_over_an_unconfirmed_item_is_left_alone(self):
        # `confirmed: none` is not a citation, and the report as a whole
        # says nothing could be confirmed. The saved corpus has this shape.
        for head in ('confirmed: none', 'confirmed: (none)', 'confirmed:'):
            with self.subTest(head=head):
                rec, out = sh.decide(self.worker_event(
                    head + '\nunconfirmed: /srv/one.json — unreadable line'))
                self.assertEqual(rec['outcome'], sh.NO_BLOCK)
                self.assertEqual(out, {})

    def test_real_items_without_paths_are_not_excused_by_an_unconfirmed_line(self):
        # Observed live 2026-09-15: three elided-path items plus one honest
        # `unconfirmed:` line about a file outside the request. The worker
        # holds the facts; only the form is wrong, so it is sent back.
        rec, out = sh.decide(self.worker_event(
            'confirmed: /tmp/.../user.rb — after_create :send_welcome_email\n'
            'confirmed: /tmp/.../notifiable.rb — concern Notifiable\n'
            'unconfirmed: UserMailer was not among the paths given'))
        self.assertEqual(rec['outcome'], sh.BLOCKED)
        self.assertEqual(rec['claims'], 2)
        self.assertEqual(rec['unconfirmed'], 1)
        self.assertIn('absolute path', out['reason'])

    def test_a_usable_item_beside_an_unconfirmed_one_is_still_judged(self):
        rec, out = sh.decide(self.worker_event(
            self.line + '\nunconfirmed: /srv/two.json — unreadable line'))
        self.assertEqual(rec['outcome'], sh.NO_BLOCK)
        self.assertEqual(rec['checks']['child_items'], 'ok')

    def test_a_code_fence_in_the_report_is_sent_back(self):
        # Measured live on Redmine: the worker answered correctly and put
        # the requested `def` line in a fence
        # (reviews/redmine-dose-2026-09-17.md section 5).
        rec, out = sh.decide(self.worker_event(
            'The last def is at line 1691:\n\n'
            '```\ndef joins_for_order_statement(order_options)\n```\n\n'
            + self.line))
        self.assertEqual(rec['outcome'], sh.BLOCKED)
        self.assertEqual(rec['checks']['code_fence'], 'violation')
        self.assertIn('code fence', out['reason'])
        self.assertIn('prose', out['reason'])

    def test_the_send_back_names_what_to_delete(self):
        # A bare fence used to produce 'code fence in the report: ```; ```',
        # which named nothing (reviews/fence-sendback-2026-09-17.md
        # section 4). The worker repaired it anyway; the next one may not.
        rec, out = sh.decide(self.worker_event(
            'The last def is at line 1691:\n\n'
            '```\ndef joins_for_order_statement(order_options)\n```\n\n'
            + self.line))
        self.assertEqual(rec['outcome'], sh.BLOCKED)
        self.assertIn('def joins_for_order_statement', out['reason'])
        self.assertIn('line 3', out['reason'])

    def test_the_shipped_default_leaves_the_cap_unenforced(self):
        # The effect of blocking on the cap has not been measured, so it
        # ships off, the way BUDGET_BYTES does. Promotion is a separate
        # decision with its own evidence.
        os.environ.pop(sh.CAP_ENV, None)
        rec, out = sh.decide(self.worker_event(
            self.line + '\n' + 'confirmed: /srv/pad.rb — ' + 'x' * 4000))
        self.assertEqual(rec['outcome'], sh.NO_BLOCK)
        self.assertEqual(rec['checks']['msg_cap'], 'violation')
        self.assertEqual(out, {})

    def test_an_unusable_cap_setting_leaves_the_cap_unenforced(self):
        for raw in ('', 'plenty', '-1', 'on'):
            with self.subTest(raw=raw):
                os.environ[sh.CAP_ENV] = raw
                rec, out = sh.decide(self.worker_event(
                    self.line + '\n' + 'confirmed: /srv/p.rb — ' + 'x' * 4000))
                self.assertEqual(rec['outcome'], sh.NO_BLOCK)

    def test_a_report_past_the_character_cap_is_sent_back(self):
        os.environ[sh.CAP_ENV] = '4000'
        # 33 of 78 runs returned past the cap and none was blocked, because
        # nothing counted the characters (reviews/cap-overflow-cause-2026-09-20.md).
        rec, out = sh.decide(self.worker_event(
            self.line + '\n' + 'confirmed: /srv/pad.rb — ' + 'x' * 4000))
        self.assertEqual(rec['outcome'], sh.BLOCKED)
        self.assertEqual(rec['checks']['msg_cap'], 'violation')
        self.assertIn('4000', out['reason'])

    def test_the_record_carries_the_limit_that_was_enforced(self):
        # The arm's proof. `msg_cap` is scored at the contract's 4000 in both
        # arms, so it cannot show that the variable reached the hook; an arm
        # that lost its variable would otherwise look like one where no
        # report overran. This is recorded on every worker stop, so the first
        # run of a block settles it -- no waiting for an overrun to occur.
        os.environ[sh.CAP_ENV] = '4000'
        rec, _ = sh.decide(self.worker_event(self.line))
        self.assertEqual(rec['cap_limit'], 4000)
        os.environ.pop(sh.CAP_ENV, None)
        rec, _ = sh.decide(self.worker_event(self.line))
        self.assertEqual(rec['cap_limit'], 0)

    def test_a_report_exactly_at_the_cap_is_not_a_violation(self):
        # `>`, not `>=`: the contract says 4000 maximum, so 4000 is allowed.
        os.environ[sh.CAP_ENV] = '4000'
        said = self.line + '\n' + 'confirmed: /srv/pad.rb — '
        rec, out = sh.decide(self.worker_event(said + 'x' * (4000 - len(said))))
        self.assertEqual(rec['chars'], 4000)
        self.assertEqual(rec['checks']['msg_cap'], 'ok')
        self.assertEqual(rec['outcome'], sh.NO_BLOCK)

    def test_the_cap_send_back_asks_for_partial_and_keeps_absolute_paths(self):
        os.environ[sh.CAP_ENV] = '4000'
        # Told only "too long", a worker can shorten its paths instead of its
        # report -- and the suppressed second stop would then deliver relative
        # paths to the parent, which is the failure send-back was built to
        # repair (sendback_retention.py:125). The reason names the repair the
        # contract already specifies (bulk-reader.md:61-66).
        rec, out = sh.decide(self.worker_event(
            self.line + '\n' + 'confirmed: /srv/pad.rb — ' + 'x' * 4000))
        self.assertIn('partial', out['reason'])
        self.assertIn('cap_reached', out['reason'])
        self.assertIn('absolute path', out['reason'])

    def test_a_report_inside_the_cap_records_the_check_as_ok(self):
        rec, out = sh.decide(self.worker_event(self.line))
        self.assertEqual(rec['checks']['msg_cap'], 'ok')
        self.assertEqual(rec['outcome'], sh.NO_BLOCK)

    def test_a_missing_path_outranks_the_cap(self):
        os.environ[sh.CAP_ENV] = '4000'
        # A report that is both unusable and too long is sent back for the
        # one that makes its facts unusable: one send-back, one repair.
        rec, out = sh.decide(self.worker_event(
            'confirmed: user.rb — class User ' + 'x' * 4000))
        self.assertEqual(rec['outcome'], sh.BLOCKED)
        self.assertIn('absolute path', out['reason'])

    def test_a_report_without_a_fence_records_the_check_as_ok(self):
        rec, out = sh.decide(self.worker_event(self.line))
        self.assertEqual(rec['outcome'], sh.NO_BLOCK)
        self.assertEqual(rec['checks']['code_fence'], 'ok')
        self.assertEqual(out, {})

    def test_a_missing_path_outranks_a_fence(self):
        # Both are violations; the worker is told the one that makes its
        # facts unusable, so the send-back asks for one repair, not two.
        rec, out = sh.decide(self.worker_event(
            '```\ndef x\n```\nconfirmed: user.rb — class User'))
        self.assertEqual(rec['outcome'], sh.BLOCKED)
        self.assertIn('absolute path', out['reason'])

    def test_a_fence_beside_only_unconfirmed_items_is_still_sent_back(self):
        # This branch exists so a worker that confirmed nothing is not asked
        # to invent a citation. Removing a fence invents nothing.
        rec, out = sh.decide(self.worker_event(
            '```\ndef x\n```\n'
            'unconfirmed: /srv/one.json — payload_sha; unreadable line'))
        self.assertEqual(rec['outcome'], sh.BLOCKED)
        self.assertIn('code fence', out['reason'])

    def test_a_short_value_outranks_a_fence(self):
        rec, out = sh.decide(self.worker_event(
            '```\ndef x\n```\n%s\nconfirmed: %s — payload_sha (64 chars): '
            'sha256:%s' % (self.line, self.src, '6' * 61)))
        self.assertEqual(rec['outcome'], sh.BLOCKED)
        self.assertIn('character', out['reason'])

    def test_a_failed_worker_turn_is_not_sent_back(self):
        # The CLI wrote these in place of a report; there is no worker
        # turn to restate. Both shapes are in the saved corpus.
        for body in ("API Error: Claude's response exceeded the 32000 "
                     "output token maximum. To configure this behavior, set "
                     "the CLAUDE_CODE_MAX_OUTPUT_TOKENS environment variable.",
                     "You've hit your session limit \u00b7 resets 3am (Asia/Tokyo)"):
            with self.subTest(body=body[:20]):
                rec, out = sh.decide(self.worker_event(body))
                self.assertEqual(rec['outcome'], sh.NO_BLOCK)
                self.assertIn('failed before it reported', rec['reason'])
                self.assertEqual(out, {})

    def test_a_report_that_mentions_an_api_error_is_still_judged(self):
        rec, _ = sh.decide(self.worker_event(
            'I hit an API Error: overloaded, retried, and read the file. '
            'Then I summarised it in prose without any citation.'))
        self.assertEqual(rec['outcome'], sh.BLOCKED)

    def test_another_agent_is_not_under_the_reader_contract(self):
        rec, _ = sh.decide(self.worker_event('No citations here.',
                                             agent_type='token-shunt:code-writer'))
        self.assertEqual(rec['outcome'], sh.NO_BLOCK)
        self.assertEqual(rec['reason'], 'not a bulk-reader worker')

    def test_a_report_absent_from_the_input_is_not_judged(self):
        rec, out = sh.decide(self.worker_event(None))
        self.assertEqual(rec['outcome'], sh.NO_BLOCK)
        self.assertIn('not in the SubagentStop input', rec['reason'])
        self.assertEqual(out, {})

    def test_re_blocking_is_declined_the_same_way(self):
        rec, out = sh.decide(self.worker_event('No citations here.',
                                               stop_hook_active=True))
        self.assertEqual(rec['outcome'], sh.SUPPRESSED)
        self.assertEqual(out, {})

    def test_the_switch_turns_the_worker_side_off_too(self):
        os.environ[sh.SWITCH_ENV] = 'off'
        self.addCleanup(os.environ.pop, sh.SWITCH_ENV, None)
        rec, out = sh.decide(self.worker_event('No citations here.'))
        self.assertEqual(rec['outcome'], sh.DISABLED)
        self.assertEqual(out, {})

    def test_the_worker_side_reads_no_transcript(self):
        reads = []
        real = sh.se.read_jsonl
        sh.se.read_jsonl = lambda p, m=None: (reads.append(p), real(p, m))[1]
        self.addCleanup(setattr, sh.se, 'read_jsonl', real)
        sh.decide(self.worker_event('No citations here.'))
        self.assertEqual(reads, [])


class RelapseTests(HookFixture):
    """The one thing a suppressed Stop still looks at.

    A parent answered the send-back in full and then ended the turn on a
    shorter message that dropped the lines again (observed once in 30 runs,
    reviews/sendback-rescue-2026-09-16.md section 3). That second Stop
    carries stop_hook_active. Everything else about suppression is
    unchanged: no general re-judging, and at most one such block per
    session, so the loop stop_hook_active prevents cannot start here.
    """

    def setUp(self):
        super().setUp()
        self.state = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.state)
        old = os.environ.get('TMPDIR')
        os.environ['TMPDIR'] = self.state
        self.addCleanup(lambda: os.environ.__setitem__('TMPDIR', old)
                        if old is not None else os.environ.pop('TMPDIR', None))

    def restated(self, closing):
        """A session whose earlier text holds the lines, ending on `closing`."""
        self.answer = closing
        rows = [ts.prompt(), ts.assistant(ts.tool_use()), ts.tool_result(),
                ts.note(result=self.line),
                ts.assistant(ts.text('Summary.')),
                ts.assistant(ts.text('Restating:\n' + self.line))]
        return self.write(rows, worker=self.line)

    def test_a_shorter_closing_message_is_sent_back_once(self):
        self.restated('In short: the user model sends the email.')
        rec, out = sh.decide(self.event(stop_hook_active=True))
        self.assertEqual(rec['outcome'], sh.BLOCKED)
        self.assertTrue(rec['relapse'])
        self.assertIn(self.line, out['reason'])
        self.assertEqual(out['decision'], 'block')

    def test_the_block_records_the_violation_it_acted_on(self):
        # S1 counts a block whose own checks are not a violation as a false
        # block; this one carries the final answer's verdict, as the
        # ordinary path does.
        self.restated('In short: the user model sends the email.')
        rec, _ = sh.decide(self.event(stop_hook_active=True))
        self.assertEqual(rec['checks']['line_retention'], 'violation')

    def test_only_one_relapse_block_per_session(self):
        self.restated('In short: the user model sends the email.')
        first, _ = sh.decide(self.event(stop_hook_active=True))
        self.assertEqual(first['outcome'], sh.BLOCKED)
        again, out = sh.decide(self.event(stop_hook_active=True))
        self.assertEqual(again['outcome'], sh.SUPPRESSED)
        self.assertEqual(out, {})

    def test_a_closing_message_that_keeps_the_lines_is_suppressed(self):
        self.restated('Done.\n' + self.line)
        rec, out = sh.decide(self.event(stop_hook_active=True))
        self.assertEqual(rec['outcome'], sh.SUPPRESSED)
        self.assertEqual(out, {})

    def test_a_repair_that_never_landed_is_suppressed(self):
        # The parent never restated the lines, so this is a failed repair.
        # Blocking it again is exactly the loop stop_hook_active stops.
        self.session_with('Still a summary.')
        rec, out = sh.decide(self.event(stop_hook_active=True))
        self.assertEqual(rec['outcome'], sh.SUPPRESSED)
        self.assertEqual(out, {})

    def test_without_the_stop_input_answer_nothing_is_judged(self):
        self.restated('In short: a summary.')
        event = self.event(stop_hook_active=True)
        event.pop('last_assistant_message')
        rec, out = sh.decide(event)
        self.assertEqual(rec['outcome'], sh.SUPPRESSED)
        self.assertEqual(out, {})

    def test_without_a_session_id_nothing_is_blocked(self):
        # The one-block budget is kept per session; with no session there is
        # no budget to spend, and an unbounded block is the loop.
        self.restated('In short: a summary.')
        rec, out = sh.decide(self.event(stop_hook_active=True, session_id=''))
        self.assertEqual(rec['outcome'], sh.SUPPRESSED)
        self.assertEqual(out, {})

    def test_the_switch_still_turns_it_off(self):
        self.restated('In short: a summary.')
        os.environ[sh.SWITCH_ENV] = 'off'
        self.addCleanup(os.environ.pop, sh.SWITCH_ENV, None)
        rec, out = sh.decide(self.event(stop_hook_active=True))
        self.assertEqual(rec['outcome'], sh.DISABLED)
        self.assertEqual(out, {})


if __name__ == '__main__':
    unittest.main()
