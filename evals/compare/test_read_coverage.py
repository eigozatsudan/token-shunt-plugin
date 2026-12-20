"""Per-file coverage from the hook's own log, and nothing from transcripts.

Design: docs/superpowers/specs/2026-09-19-targeted-read-coverage-design.md

The denominator (totalLines) exists only in the PostToolUse event, so this
reads what `plugin/hooks/record-coverage` wrote and never parses a
transcript. It reports what the parent did; it does not score it.
"""
import json
import re
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).parent))
import read_coverage  # noqa: E402


def line(path='/c/a.py', start=1, lines=10, total=100, bytes=500,
         session='s1', agent=None, agent_type=None, offset=1, limit=10,
         is_error=False):
    return {'hook': 'record-coverage', 'session_id': session, 'agent_id': agent,
            'agent_type': agent_type, 'file_path': path, 'start': start,
            'lines': lines, 'total': total, 'bytes': bytes, 'offset': offset,
            'limit': limit, 'is_error': is_error}


class CoverageTests(unittest.TestCase):
    def only(self, *records):
        got = read_coverage.rows(list(records))
        self.assertEqual(1, len(got), got)
        return got[0]

    def logs(self, *named):
        """Records loaded from real files, so the path and name are real."""
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        records = []
        for name, *entries in named:
            path = Path(temp.name) / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(''.join(json.dumps(e) + '\n' for e in entries))
            records.extend(read_coverage.load(str(path)))
        return records

    def test_two_overlapping_reads_count_the_shared_lines_once(self):
        got = self.only(line(start=1, lines=10), line(start=6, lines=10))
        self.assertEqual(15, got['covered'])
        self.assertEqual(5, got['overlap'])
        self.assertEqual(1, got['segments'])
        self.assertEqual(2, got['reads'])

    def test_adjacent_reads_make_one_segment(self):
        got = self.only(line(start=1, lines=10), line(start=11, lines=10))
        self.assertEqual((20, 0, 1), (got['covered'], got['overlap'], got['segments']))

    def test_reads_with_a_gap_stay_two_segments(self):
        got = self.only(line(start=1, lines=10), line(start=50, lines=10))
        self.assertEqual((20, 0, 2), (got['covered'], got['overlap'], got['segments']))

    def test_one_full_read_is_complete_coverage(self):
        got = self.only(line(start=1, lines=100, total=100, offset=None, limit=None))
        self.assertEqual(1.0, got['coverage'])

    def test_a_failed_read_is_counted_but_covers_nothing(self):
        got = self.only(line(start=1, lines=10),
                        line(start=None, lines=None, total=None, bytes=0,
                             is_error=True))
        self.assertEqual((2, 10), (got['reads'], got['covered']))

    def test_a_file_that_changed_size_reports_no_rate(self):
        # An Edit between two reads moves the denominator. Averaging across
        # it would be a number nobody can defend.
        got = self.only(line(start=1, lines=10, total=100),
                        line(start=20, lines=10, total=140))
        self.assertIs(True, got['total_changed'])
        self.assertIsNone(got['coverage'])
        self.assertEqual(140, got['total'])

    def test_parent_and_worker_are_separate_rows(self):
        got = read_coverage.rows([line(agent=None), line(agent='a7')])
        self.assertEqual([True, False], [r['parent'] for r in got])
        self.assertEqual([10, 10], [r['covered'] for r in got])

    def test_a_named_parent_is_counted(self):
        self.assertTrue(read_coverage.rows([line(agent_type='reviewer')])[0]['parent'])

    def test_a_worker_known_only_by_its_type_is_not_filed_as_the_parent(self):
        # A plugin worker can still be recognised when agent_id is absent.
        got = read_coverage.rows([
            line(agent=None, start=1, lines=10),
            line(agent=None, agent_type='token-shunt:bulk-reader',
                 start=1, lines=100)])
        self.assertEqual(2, len(got))
        self.assertEqual([True, False], [r['parent'] for r in got])
        self.assertEqual([10, 100], [r['covered'] for r in got])

    def test_a_read_past_the_end_of_the_file_reports_no_rate(self):
        # check-reader-contract:143 treats start+count-1 <= total as a
        # validity condition. Broken data is not a coverage of 1.4.
        got = self.only(line(start=1, lines=140, total=100))
        self.assertIs(True, got['impossible'])
        self.assertIsNone(got['coverage'])

    def test_the_rollup_leaves_out_the_rows_with_no_rate(self):
        got = read_coverage.rollup(read_coverage.rows([
            line(path='/c/a.py', start=1, lines=25, total=100),
            line(path='/c/b.py', start=1, lines=10, total=100),
            line(path='/c/b.py', start=20, lines=10, total=140)]))
        self.assertEqual(1, got['files'])
        self.assertEqual(25, got['covered'])
        self.assertEqual(100, got['total'])
        self.assertEqual(0.25, got['coverage'])
        self.assertEqual(1, got['excluded'])

    def test_two_sessions_in_one_log_are_reported(self):
        # A follow-up turn that starts a new session would split one
        # conversation's coverage in two and read as a lower rate.
        self.assertEqual(['s1', 's2'], read_coverage.sessions(
            [line(session='s1'), line(session='s2'), line(session='s1')]))


    def test_the_rollup_counts_the_parent_and_the_worker_apart(self):
        # Worker rows sit at 1.0 by design (section 6), so a rollup that
        # mixes them always reads high: 30/100 for the parent plus 100/100
        # for a worker prints as 0.65 and hides the parent's actual 0.30.
        counted = read_coverage.rows([
            line(path='/c/a.py', start=1, lines=30, total=100),
            line(path='/c/b.py', agent='a7', start=1, lines=100, total=100)])
        parent = read_coverage.rollup(counted, parent=True)
        worker = read_coverage.rollup(counted, parent=False)
        self.assertEqual((1, 30, 100, 0.30),
                         (parent['files'], parent['covered'], parent['total'],
                          parent['coverage']))
        self.assertEqual((1, 100, 100, 1.0),
                         (worker['files'], worker['covered'], worker['total'],
                          worker['coverage']))

    def test_the_rollup_carries_the_absolute_amounts(self):
        # A parent that read lines 1-50 ten times has the same coverage as
        # one that read them once and ten times the pollution.
        counted = read_coverage.rows([line(start=1, lines=10, bytes=500),
                                      line(start=1, lines=10, bytes=500)])
        got = read_coverage.rollup(counted)
        self.assertEqual((10, 1000), (got['overlap'], got['bytes']))

    def test_the_rollup_names_each_reason_a_row_was_left_out(self):
        # The docstring says the exclusion drops the files an edit touched.
        # One number folded five reasons together and could not say so.
        counted = read_coverage.rows([
            line(path='/c/ok.py', start=1, lines=25, total=100),
            line(path='/c/edited.py', start=1, lines=10, total=100),
            line(path='/c/edited.py', start=20, lines=10, total=140),
            line(path='/c/over.py', start=1, lines=140, total=100),
            line(path='/c/failed.py', start=None, lines=None, total=None,
                 bytes=0, is_error=True)])
        got = read_coverage.rollup(counted)
        self.assertEqual(3, got['excluded'])
        self.assertEqual(1, got['excluded_changed'])
        self.assertEqual(1, got['excluded_impossible'])
        self.assertEqual(1, got['excluded_no_total'])

    def test_a_read_without_offset_or_limit_is_counted_as_a_full_file_read(self):
        # The motive for this instrument is that 18 of 21 parent reads were
        # targeted. A whole-file Read truncated by
        # CLAUDE_CODE_FILE_READ_MAX_OUTPUT_TOKENS is recorded in exactly the
        # shape of a deliberate slice, and this count is the only tell.
        # It is a count, not a threshold.
        got = self.only(line(start=1, lines=10, offset=1, limit=10),
                        line(start=1, lines=100, offset=None, limit=None))
        self.assertEqual(1, got['full_file_reads'])
        self.assertEqual(0, self.only(line(offset=1, limit=10))['full_file_reads'])
        self.assertEqual(1, self.only(line(offset=None, limit=None))['full_file_reads'])

    def test_two_turns_of_one_conversation_are_one_row(self):
        # run.sh exports TOKEN_SHUNT_HOOK_LOG=$out.hooklog per CLI call and
        # run_followups gives every follow-up turn its own $first.turnN.jsonl,
        # so ONE conversation writes several hooklogs under one session id.
        # Sequential recovery across turns is the phenomenon this instrument
        # was built for: grouping on the raw basename reports 0.30 twice
        # where the parent actually recovered 0.60 of the file.
        records = self.logs(
            ('deep-read.plugin.jsonl.hooklog', line(start=1, lines=30, total=100)),
            ('deep-read.plugin.jsonl.turn2.jsonl.hooklog',
             line(start=31, lines=30, total=100)))
        got = read_coverage.rows(records)
        self.assertEqual(1, len(got), got)
        self.assertEqual(60, got[0]['covered'])
        self.assertEqual(0.60, got[0]['coverage'])
        self.assertEqual('deep-read.plugin.jsonl', got[0]['conversation'])
        self.assertEqual(0.60, read_coverage.rollup(got)['coverage'])

    def test_every_hooklog_that_fed_a_row_is_named_in_it(self):
        # The row now merges several logs, so one basename would be a
        # silent choice among them. All of them ride, sorted.
        got = read_coverage.rows(self.logs(
            ('deep-read.plugin.jsonl.turn2.jsonl.hooklog', line(start=31, lines=30)),
            ('deep-read.plugin.jsonl.hooklog', line(start=1, lines=30))))
        self.assertEqual(1, len(got), got)
        self.assertEqual('deep-read.plugin.jsonl.hooklog;'
                         'deep-read.plugin.jsonl.turn2.jsonl.hooklog',
                         got[0]['source'])
        self.assertEqual(2, got[0]['sources'])

    def test_the_two_arms_of_one_case_stay_apart(self):
        # The section 9 salvage glob pours every run, mode and case into one
        # CSV, and the run directories are deleted right after. Without the
        # basename the arm and the case can never be recovered.
        names = ('deep-read.plugin.jsonl.hooklog', 'deep-read.direct.jsonl.hooklog')
        got = read_coverage.rows(self.logs(*((n, line(start=1, lines=10))
                                             for n in names)))
        self.assertEqual([names[1], names[0]], [r['source'] for r in got])
        self.assertEqual(['deep-read.direct.jsonl', 'deep-read.plugin.jsonl'],
                         [r['conversation'] for r in got])

    def test_the_same_case_in_two_runs_stays_apart(self):
        # The documented glob is run.*/transcripts/*.hooklog: two runs of one
        # case share every other key field, and merging them would union two
        # different parents' reads into one impossible row.
        got = read_coverage.rows(self.logs(
            ('run.aaaa/transcripts/deep-read.plugin.jsonl.hooklog',
             line(start=1, lines=30)),
            ('run.bbbb/transcripts/deep-read.plugin.jsonl.hooklog',
             line(start=31, lines=30))))
        self.assertEqual(2, len(got), got)
        self.assertEqual(['run.aaaa', 'run.bbbb'], [r['run'] for r in got])
        self.assertEqual([30, 30], [r['covered'] for r in got])

    def test_a_name_that_matches_no_pattern_is_its_own_conversation(self):
        got = read_coverage.rows(self.logs(('hooklog', line())))
        self.assertEqual('hooklog', got[0]['conversation'])
        self.assertEqual('', got[0]['run'])


class LoadTests(unittest.TestCase):
    def test_other_hooks_lines_are_ignored(self):
        # The hook log is shared: check-file-size writes {hook,decision,...}
        # into the same file.
        with tempfile.NamedTemporaryFile('w', suffix='.hooklog',
                                         delete=False) as handle:
            handle.write(json.dumps({'hook': 'check-file-size',
                                     'decision': 'deny'}) + '\n')
            handle.write(json.dumps(line()) + '\n')
            handle.write('truncated{\n')
            name = handle.name
        self.addCleanup(lambda: Path(name).unlink())
        self.assertEqual(1, len(read_coverage.load(name)))


import json as _json
import os
import subprocess

HOOK = Path(__file__).resolve().parents[2] / 'plugin' / 'hooks' / 'record-coverage'


class EndToEndTests(unittest.TestCase):
    """Three real Reads through the real hook, then the real aggregator."""

    def test_the_two_ends_of_the_instrument_agree(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        log = Path(temp.name) / 'hooklog'
        env = {k: v for k, v in os.environ.items()
               if not k.startswith('TOKEN_SHUNT_')}
        env['TOKEN_SHUNT_HOOK_LOG'] = str(log)
        # 1-40, 31-70, 120-139 of a 200-line file: one overlap of ten lines
        # and one gap, so every column has a value worth getting wrong.
        for start, count in ((1, 40), (31, 40), (120, 20)):
            body = {'hook_event_name': 'PostToolUse', 'tool_name': 'Read',
                    'session_id': 'e2e', 'agent_id': None, 'agent_type': None,
                    'tool_input': {'file_path': '/c/big.py',
                                   'offset': start, 'limit': count},
                    'tool_response': {'type': 'text', 'file': {
                        'filePath': '/c/big.py', 'content': 'x' * (count * 30),
                        'startLine': start, 'numLines': count,
                        'totalLines': 200}}}
            result = subprocess.run([sys.executable, str(HOOK)],
                                    input=_json.dumps(body), text=True,
                                    timeout=10, capture_output=True, env=env)
            self.assertEqual((0, ''), (result.returncode, result.stdout))

        got = read_coverage.rows(read_coverage.load(str(log)))
        self.assertEqual(1, len(got))
        row = got[0]
        # 1-70 is 70 lines, 120-139 is 20: 90 of 200.
        self.assertIs(True, row['parent'])
        self.assertEqual(3, row['reads'])
        self.assertEqual(90, row['covered'])
        self.assertEqual(200, row['total'])
        self.assertEqual(0.45, row['coverage'])
        self.assertEqual(10, row['overlap'])
        self.assertEqual(2, row['segments'])
        self.assertEqual(3000, row['bytes'])
        self.assertIs(False, row['total_changed'])
        self.assertIs(False, row['impossible'])


class MainTests(unittest.TestCase):
    """What lands in the committed CSV, and what only warns beside it."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def log(self, name, *records):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(''.join(json.dumps(r) + '\n' for r in records))
        return str(path)

    def run_main(self, *argv):
        import contextlib
        import io
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = read_coverage.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_an_unreadable_input_stops_before_anything_is_written(self):
        # Section 9 salvages with `> reviews/data/....csv`, so the shell
        # creates the CSV first. Failing mid-write commits an empty file
        # that looks like "no data" just as the run directory disappears.
        good = self.log('a.hooklog', line(start=1, lines=10))
        code, out, err = self.run_main(good, str(self.root / 'missing.hooklog'))
        self.assertNotEqual(0, code)
        self.assertEqual('', out)
        self.assertIn('missing.hooklog', err)

    def test_a_log_with_no_coverage_rows_says_so_in_the_file(self):
        empty = self.log('b.hooklog', {'hook': 'check-file-size',
                                       'decision': 'deny'})
        code, out, err = self.run_main(empty)
        self.assertEqual(0, code)
        self.assertEqual('# NO COVERAGE ROWS', out.splitlines()[0])

    def test_the_csv_carries_the_rollup_and_the_caveat_itself(self):
        # stderr is not committed; the CSV is.
        path = self.log('c.hooklog', line(start=1, lines=30, total=100))
        code, out, err = self.run_main(path)
        head = [l for l in out.splitlines() if l.startswith('#')]
        self.assertTrue(out.startswith('#'), out)
        self.assertTrue(any('parent' in l and 'coverage=0.3000' in l for l in head), head)
        self.assertTrue(any('worker' in l for l in head), head)
        self.assertTrue(any('not' in l and 'ranking' in l for l in head), head)
        self.assertIn('source,', out)
        self.assertIn('full_file_reads', out)

    def test_two_sessions_warn_only_when_they_share_one_conversation(self):
        # Forty cases in two arms across several runs are hundreds of files
        # and hundreds of session ids, so counting across the whole input
        # fires every time and can never point at what section 8.7 wants:
        # one conversation split by `--resume`.
        one = self.log('d.plugin.jsonl.hooklog', line(session='s1'))
        two = self.log('e.plugin.jsonl.hooklog', line(session='s2'))
        self.assertNotIn('WARNING', self.run_main(one, two)[2])
        # The same case in two runs is two conversations, not a split one.
        a = self.log('run.aaaa/transcripts/d.plugin.jsonl.hooklog',
                     line(session='s1'))
        b = self.log('run.bbbb/transcripts/d.plugin.jsonl.hooklog',
                     line(session='s9'))
        self.assertNotIn('WARNING', self.run_main(a, b)[2])
        # Two turns of ONE conversation under two session ids: the `--resume`
        # split, and the only thing this warning is for.
        first = self.log('g.plugin.jsonl.hooklog', line(session='s1'))
        turn = self.log('g.plugin.jsonl.turn2.jsonl.hooklog', line(session='s2'))
        err = self.run_main(first, turn)[2]
        self.assertIn('WARNING', err)
        self.assertIn('g.plugin.jsonl', err)
        # One log holding two ids is still the same fault.
        split = self.log('f.plugin.jsonl.hooklog', line(session='s1'),
                         line(session='s2'))
        self.assertIn('WARNING', self.run_main(split)[2])

    def test_the_csv_names_the_run_and_the_conversation(self):
        path = self.log('run.aaaa/transcripts/h.plugin.jsonl.hooklog',
                        line(start=1, lines=30, total=100))
        out = self.run_main(path)[1]
        header = [l for l in out.splitlines() if l.startswith('run,')]
        self.assertEqual(1, len(header), out)
        self.assertIn('run,conversation,source,', header[0])
        self.assertIn('run.aaaa,h.plugin.jsonl,h.plugin.jsonl.hooklog,', out)

    def test_a_log_with_no_parent_row_at_all_warns(self):
        # If the parent test ever stops matching, the parent vanishes from
        # the CSV and the near-1.0 worker rate prints unremarked.
        path = self.log('g.hooklog', line(agent='a7'))
        self.assertIn('WARNING', self.run_main(path)[2])

    def test_the_stderr_summary_keeps_parent_and_worker_on_separate_lines(self):
        path = self.log('h.hooklog', line(start=1, lines=30, total=100),
                        line(path='/c/w.py', agent='a7', start=1, lines=100,
                             total=100))
        err = self.run_main(path)[2]
        self.assertTrue(any(l.startswith('# parent') and 'coverage=0.3000' in l
                            for l in err.splitlines()), err)
        self.assertTrue(any(l.startswith('# worker') and 'coverage=1.0000' in l
                            for l in err.splitlines()), err)


class RunnerNamingTests(unittest.TestCase):
    """`conversation` is a claim about run.sh's file names. Pin them together.

    `_conversation` strips `.turnN.jsonl` because that is how
    `run_followups` names a follow-up turn and how `_claude_call` names the
    hook log beside it. Nothing else asserts those two agree, so a rename in
    run.sh would silently split one conversation's turns into a row each and
    halve the rate -- which is the defect this test exists to stop from
    coming back.
    """
    RUN_SH = Path(__file__).resolve().parent / 'run.sh'

    def setUp(self):
        self.source = self.RUN_SH.read_text(encoding='utf-8')

    def literal(self, pattern, what):
        found = re.search(pattern, self.source)
        self.assertIsNotNone(
            found, '%s no longer matches run.sh; read_coverage._conversation '
                   'is guessing at a layout that changed' % what)
        return found.group('suffix')

    def test_a_follow_up_turns_hooklog_is_the_same_conversation(self):
        turn = self.literal(r'run_claude_resume\s+"\$prompt"\s+'
                            r'"\$first(?P<suffix>[^"]*)"', 'the follow-up name')
        log = self.literal(r'export TOKEN_SHUNT_HOOK_LOG=\$out(?P<suffix>\S*)',
                           'the hook log name')
        first = 'django-multiturn-context.auto.jsonl'
        second = first + turn.replace('$((n + 2))', '2')
        self.assertEqual(read_coverage._conversation(first + log),
                         read_coverage._conversation(second + log))
        self.assertEqual(first, read_coverage._conversation(second + log))
