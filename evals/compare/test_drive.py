"""The loop that spends, and the three things that stop it.

Every guard this repository has built exists because a loop ran past one:
a $30 cap reached $36.55 with no checkpoint (reviews/scope-interleaved-
2026-09-17.md section 6), an hour of CLI downtime left 450 barren run
directories (reviews/django-dose-2026-09-17.md section 7.2), and a
measurement is only pre-registered if the wording it ran under is the
wording that was registered (reviews/parent-no-read-rate-2026-09-17.md
section 0). The guards are tools; this is the loop that obeys them.

The runner is injected through TS_RUNNER so the loop can be exercised
without a model call.
"""
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest

DRIVE = Path(__file__).parent / "drive.sh"

STOPPED = 3
USAGE = 2


class DriveFixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.runs = self.root / "runs"
        self.runs.mkdir()
        self.log = self.root / "runner.log"
        self.catalog = self.root / "test-cases.json"
        self.catalog.write_text(json.dumps({"cases": [
            {"id": x, "modes": ["auto"]} for x in ("c1", "c2")]}))

    def runner(self, body):
        """A stand-in for run.sh, recording each call in runner.log."""
        path = self.root / "fake-runner.sh"
        path.write_text("#!/usr/bin/env bash\n"
                        'echo call >> "%s"\n' % self.log + body + "\n")
        path.chmod(path.stat().st_mode | stat.S_IEXEC)
        return str(path)

    def completing_runner(self, cases=("c1", "c2")):
        """Writes a run directory with a summary naming every case."""
        summary = json.dumps({"cases": {c: {"modes": {"auto": {"verdict": "pass"}}} for c in cases}})
        return self.runner(
            'd=$(mktemp -d "%s/run.XXXXXXXX")\n' % self.runs
            + 'mkdir -p "$d/transcripts"\n'
            + "jq --argjson result '" + summary + "' '. + $result' "
            + '<<<"$TS_EXPECTED_PLAN" > "$d/summary.json"')

    def barren_runner(self):
        """Fails the way the CLI outage failed: a directory and nothing in it."""
        return self.runner('mktemp -d "%s/run.XXXXXXXX" >/dev/null\nexit 1'
                           % self.runs)

    def calls(self):
        if not self.log.exists():
            return 0
        return len(self.log.read_text().split())

    def drive(self, *args, runner=None, env=None):
        environ = dict(os.environ)
        if runner:
            environ["TS_RUNNER"] = runner
        environ.update(env or {})
        if '--cases-file' not in args and 'auto-small-files' not in args:
            args += ('--cases-file', str(self.catalog))
        return subprocess.run(["bash", str(DRIVE), *args],
                              capture_output=True, text=True, env=environ)


class TargetTests(DriveFixture):
    def test_driver_counts_the_directory_used_by_real_runner_setup(self):
        # Run the standard runner up to planning, with no model calls.
        runner = self.runner(
            'source "%s"\n' % DRIVE.with_name('run.sh').resolve()
            + 'setup_run || exit 1\n'
            + '''echo '{"total_cost_usd": 0.50}' > "$TRD/case.jsonl"\n'''
            + '''jq '.cases = {"auto-small-files":{"modes":
                (.planned | map({key:.mode,value:{verdict:"pass"}}) | from_entries)}}' "$MANIFEST" > "$RUN_ROOT/summary.json"''')
        runs = self.root / 'custom runs'
        relative = os.path.relpath(runs)
        got = self.drive('--pairs', '1', '--runs', relative, '--max-runs', '1',
                         '--cases', 'auto-small-files', runner=runner)
        self.assertEqual(got.returncode, 0, got.stderr)
        manifest, = runs.glob('run.*/manifest.json')
        plan = json.loads(manifest.read_text())
        self.assertEqual(len(plan['planned']), 4)
        self.assertEqual({p['case'] for p in plan['planned']}, {'auto-small-files'})
        capped = self.drive('--pairs', '2', '--runs', relative, '--cap', '0.50',
                            '--cases', 'auto-small-files', runner=runner)
        self.assertEqual(capped.returncode, STOPPED, capped.stderr)
        self.assertIn('cap', capped.stderr)
        self.assertEqual(self.calls(), 1)

    def test_incomplete_or_different_arms_are_not_reused(self):
        runner = self.completing_runner()
        args = ("--pairs", "1", "--runs", str(self.runs), "--cases", "c1,c2")
        self.assertEqual(self.drive(*args, runner=runner).returncode, 0)
        first, = self.runs.glob('*/summary.json')
        data = json.loads(first.read_text())
        data["cases"]["c1"]["modes"] = {"direct": {"verdict": "pass"}}
        first.write_text(json.dumps(data))
        for i, env in enumerate(({}, {"SENDBACK": "on"}, {"WORKER_MSG_CAP": "4000"},
                                 {"SESSION_BUDGET_BYTES": "5"}), start=2):
            got = self.drive(*args, runner=runner, env=env)
            self.assertEqual(got.returncode, 0, got.stderr)
            self.assertEqual(self.calls(), i)
        self.assertEqual(self.drive(*args, runner=runner).returncode, 0)
        self.assertEqual(self.calls(), 5)

    def test_quality_failure_counts_but_missing_measurement_does_not(self):
        runner = self.completing_runner()
        args = ("--pairs", "1", "--runs", str(self.runs))
        self.assertEqual(self.drive(*args, runner=runner).returncode, 0)
        first, = self.runs.glob('*/summary.json')
        data = json.loads(first.read_text())
        outcome = data["cases"]["c1"]["modes"]["auto"]
        for check, calls in (("accuracy", 1), ("run", 2)):
            outcome.update(verdict="fail", checks={check: False})
            first.write_text(json.dumps(data))
            self.assertEqual(self.drive(*args, runner=runner).returncode, 0)
            self.assertEqual(self.calls(), calls)

    def test_reported_spend_stops_the_next_call_inside_a_run(self):
        cli = self.root / 'claude'
        cli.write_text("""#!/bin/sh
echo call >> "$0.calls"
echo '{"total_cost_usd":0.5}'
""")
        cli.chmod(0o755)
        runner = self.runner(
            'source "%s"\n' % DRIVE.with_name('run.sh').resolve()
            + 'setup_run || exit 1\n'
            + 'run_claude probe "$TRD/probe.jsonl"\n'
            + 'run_claude_resume followup "$TRD/turn2.jsonl" id\n')
        got = self.drive('--pairs', '1', '--runs', str(self.runs), '--cap', '0.5',
                         '--cases', 'auto-small-files', runner=runner,
                         env={'PATH': str(self.root) + os.pathsep + os.environ['PATH']})
        self.assertEqual(got.returncode, STOPPED, got.stderr)
        self.assertEqual(cli.with_suffix('.calls').read_text().splitlines(), ['call'])
        self.assertEqual(self.calls(), 1)

    def test_a_typo_in_a_mixed_selection_never_bills_the_valid_case(self):
        got = self.drive("--pairs", "1", "--runs", str(self.runs),
                         "--cases", "c1,typo", runner=self.completing_runner())
        self.assertEqual(got.returncode, USAGE)
        self.assertEqual(self.calls(), 0)

    def test_it_runs_until_the_target_is_reached(self):
        got = self.drive("--pairs", "3", "--runs", str(self.runs),
                         runner=self.completing_runner())
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertEqual(self.calls(), 3)

    def test_it_counts_completed_runs_not_directories(self):
        # A run directory is not a measurement; the summary naming the cases
        # is. A driver counting directories would call the target reached
        # after two calls and exit 0; this one runs out its bound instead.
        got = self.drive("--pairs", "2", "--runs", str(self.runs),
                         "--max-barren", "99",
                         runner=self.runner(
                             'mktemp -d "%s/run.XXXXXXXX" >/dev/null' % self.runs))
        self.assertEqual(got.returncode, STOPPED, got.stderr)
        self.assertEqual(self.calls(), 4)

    def test_a_summary_missing_a_case_does_not_count(self):
        # Both arms have to be there: one arm is half a measurement. Nothing
        # here is barren, so only the absolute bound ends this.
        got = self.drive("--pairs", "1", "--runs", str(self.runs),
                         "--cases", "c1,c2", "--max-barren", "3",
                         runner=self.completing_runner(cases=("c1",)))
        self.assertEqual(got.returncode, STOPPED, got.stderr)
        self.assertEqual(self.calls(), 2)

    def test_the_loop_always_has_an_absolute_bound(self):
        # Neither guard fires here: every run leaves a summary, and nothing
        # bills. Without a bound on attempts the loop would never return.
        got = self.drive("--pairs", "5", "--runs", str(self.runs),
                         "--cases", "c1,c2", "--max-runs", "2",
                         runner=self.completing_runner(cases=("c1",)))
        self.assertEqual(got.returncode, STOPPED, got.stderr)
        self.assertEqual(self.calls(), 2)
        self.assertIn("2", got.stderr)


class StopTests(DriveFixture):
    def test_a_runner_that_never_completes_stops_at_the_barren_cap(self):
        # The 450-directory failure. Without this the loop never ends.
        got = self.drive("--pairs", "50", "--runs", str(self.runs),
                         "--max-barren", "4",
                         runner=self.barren_runner())
        self.assertEqual(got.returncode, STOPPED, got.stderr)
        self.assertLessEqual(self.calls(), 4)
        self.assertIn("summary.json", got.stderr)

    def test_the_spend_cap_stops_the_loop(self):
        # Each call bills a transcript; the cap has to end it before target.
        runner = self.runner(
            'd=$(mktemp -d "%s/run.XXXXXXXX")\nmkdir -p "$d/transcripts"\n' % self.runs
            + 'echo \'{"total_cost_usd": 0.5}\' > "$d/transcripts/t.jsonl"\n'
            + 'cat > "$d/summary.json" <<\'EOF\'\n'
            + json.dumps({"cases": {"c1": {}, "c2": {}}}) + "\nEOF")
        got = self.drive("--pairs", "20", "--runs", str(self.runs),
                         "--cap", "1.2", "--reserve", "0.5", runner=runner)
        self.assertEqual(got.returncode, STOPPED, got.stderr)
        self.assertLess(self.calls(), 20)
        self.assertIn("cap", got.stderr)

    def test_a_changed_prompt_stops_the_loop_before_the_next_run(self):
        # A measurement is pre-registered only if the wording it ran under is
        # the wording registered. Editing cases.json mid-block ends it.
        cases = self.root / "cases.json"
        cases.write_text(json.dumps(
            {"cases": [{"id": "c1", "modes": ["auto"], "prompt_delegate": "one"},
                       {"id": "c2", "modes": ["auto"], "prompt_delegate": "two"}]}))
        runner = self.runner(
            'd=$(mktemp -d "%s/run.XXXXXXXX")\n' % self.runs
            + 'cat > "$d/summary.json" <<\'EOF\'\n'
            + json.dumps({"cases": {"c1": {}, "c2": {}}}) + "\nEOF\n"
            + 'n=$(cat "%s" | wc -l)\n' % self.log
            + 'if [ "$n" -ge 2 ]; then\n'
            + '  printf %%s \'{"cases":[{"id":"c1","prompt_delegate":"CHANGED"},'
              '{"id":"c2","prompt_delegate":"two"}]}\' > "%s"\nfi' % cases)
        got = self.drive("--pairs", "9", "--runs", str(self.runs),
                         "--cases", "c1,c2", "--cases-file", str(cases),
                         runner=runner)
        self.assertEqual(got.returncode, STOPPED, got.stderr)
        self.assertLess(self.calls(), 9)
        self.assertIn("prompt", got.stderr)

    def test_an_unchanged_prompt_never_stops_the_loop(self):
        cases = self.root / "cases.json"
        cases.write_text(json.dumps(
            {"cases": [{"id": "c1", "modes": ["auto"], "prompt_delegate": "one"},
                       {"id": "c2", "modes": ["auto"], "prompt_delegate": "two"}]}))
        got = self.drive("--pairs", "2", "--runs", str(self.runs),
                         "--cases", "c1,c2", "--cases-file", str(cases),
                         runner=self.completing_runner())
        self.assertEqual(got.returncode, 0, got.stderr)
        self.assertEqual(self.calls(), 2)


class UsageTests(DriveFixture):
    def test_a_missing_target_is_a_usage_error(self):
        got = self.drive("--runs", str(self.runs),
                         runner=self.completing_runner())
        self.assertEqual(got.returncode, USAGE, got.stdout)

    def test_a_target_that_is_not_a_number_is_a_usage_error(self):
        got = self.drive("--pairs", "many", "--runs", str(self.runs),
                         runner=self.completing_runner())
        self.assertEqual(got.returncode, USAGE, got.stdout)
        self.assertIn("pairs", got.stderr)

    def test_a_reserve_without_a_cap_is_a_usage_error(self):
        # spend.py refuses it; the loop must refuse it too rather than run
        # believing a stop rule is on.
        got = self.drive("--pairs", "1", "--runs", str(self.runs),
                         "--reserve", "0.5", runner=self.completing_runner())
        self.assertEqual(got.returncode, USAGE, got.stdout)

    def test_a_cap_the_guard_rejects_is_a_usage_error_not_a_stop(self):
        # spend.py exits 2 for a mistyped cap and 3 for a real stop. Folding
        # them together is exactly the confusion those codes exist to
        # prevent: the block would look finished because a flag was wrong.
        got = self.drive("--pairs", "3", "--runs", str(self.runs),
                         "--cap", "twenty-one",
                         runner=self.completing_runner())
        self.assertEqual(got.returncode, USAGE, got.stderr)
        self.assertEqual(self.calls(), 0)

    def test_a_reserve_the_guard_rejects_is_a_usage_error_not_a_stop(self):
        got = self.drive("--pairs", "3", "--runs", str(self.runs),
                         "--cap", "21", "--reserve", "lots",
                         runner=self.completing_runner())
        self.assertEqual(got.returncode, USAGE, got.stderr)
        self.assertEqual(self.calls(), 0)

    def test_stopping_is_not_the_usage_code(self):
        stop = self.drive("--pairs", "9", "--runs", str(self.runs),
                          "--max-barren", "2", runner=self.barren_runner())
        bad = self.drive("--pairs", "0", "--runs", str(self.runs),
                         runner=self.completing_runner())
        self.assertEqual(stop.returncode, STOPPED)
        self.assertEqual(bad.returncode, USAGE)


if __name__ == "__main__":
    unittest.main()
