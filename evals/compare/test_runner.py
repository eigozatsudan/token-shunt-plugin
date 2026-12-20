"""Exercise the runner's real reset/selection functions without a model call."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


class RunnerIsolationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.compare = Path(self.temp.name) / "evals" / "compare"
        self.compare.mkdir(parents=True)
        source = Path(__file__).parent
        # judge.py imports parent_turn_reads for the follow-up turn file
        # naming; a module missing here makes the selftest abort run.sh.
        for name in ("run.sh", "run_plan.py", "cases.json", "judge.py", "routing_checks.py",
                     "flow_checks.py", "report_text.py", "writer_unittest_check.py",
                     "parent_turn_reads.py"):
            shutil.copy2(source / name, self.compare / name)
        for name in ("rails", "codegen"):
            shutil.copytree(source / "fixtures" / name,
                            self.compare / "fixtures" / name)

    def shell(self, code, *args):
        return subprocess.run(
            ["bash", "-c", 'source "$1"\n' + code, "review-test",
             str(self.compare / "run.sh"), *args],
            text=True, capture_output=True)

    def test_startup_failure_invalidates_previous_summary(self):
        summary = self.compare / "last-run.json"
        summary.write_text('{"selected_run_valid":true,"release_eligible":true}')
        # A broken fixture source fails after planning, before any CLI call.
        shutil.rmtree(self.compare / "fixtures" / "rails")
        bindir = Path(self.temp.name) / "bin"
        bindir.mkdir()
        cli = bindir / "claude"
        cli.write_text("#!/bin/sh\nexit 99\n")
        cli.chmod(0o755)
        result = subprocess.run(["bash", str(self.compare / "run.sh")],
                                env={**os.environ, "PATH": str(bindir) + os.pathsep + os.environ["PATH"]},
                                capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        verdict = json.loads(summary.read_text())
        self.assertFalse(verdict["selected_run_valid"])
        self.assertFalse(verdict["release_eligible"])
        self.assertIn("incomplete", verdict["errors"][0])

    def test_every_mode_starts_with_clean_targets_and_restored_references(self):
        result = self.shell('''
ONLY=''; SUITE=''; setup_run || exit 1
gen_fixtures || exit 2
original=$(cat "$FIX/codegen/greeter.py")
printf 'evidence' > "$VRD/retained.json"
printf 'old target' > "$TMP/large_test.py"
printf 'old target' > "$TMP/small_cfg.json"
printf 'old target' > "$FIX/codegen/out/old.py"
printf 'mutated reference' > "$FIX/codegen/greeter.py"
printf 'mutated fixture' > "$GEN/bulk_facts.py"
gen_fixtures || exit 3
[[ ! -e $TMP/large_test.py && ! -e $TMP/small_cfg.json ]] || exit 4
[[ ! -e $FIX/codegen/out/old.py ]] || exit 5
[[ $(cat "$FIX/codegen/greeter.py") == "$original" ]] || exit 6
[[ $(wc -c < "$GEN/bulk_facts.py") -gt 65536 ]] || exit 7
[[ -s $VRD/retained.json ]] || exit 8
''')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_edit_hint_gold_and_prompts_agree_with_disk_check(self):
        result = self.shell('''
ONLY=auto-edit-grep-location; SUITE=B; setup_run || exit 1
gen_fixtures || exit 2
cp "$GEN/edit_hint.py" "$SNAP/auto-edit-grep-location.edit_hint.pre"
python3 - "$GEN" "$CMP/cases.json" <<'PY'
import json, sys
from pathlib import Path
gen = Path(sys.argv[1])
case = next(c for c in json.loads(Path(sys.argv[2]).read_text())['cases']
            if c['id'] == 'auto-edit-grep-location')
gold, = json.loads((gen / 'gold-edit-hint.json').read_text())
for key in ('prompt_direct', 'prompt_delegate'):
    assert gold in case[key]
target = gen / 'edit_hint.py'
body = target.read_bytes()
old = case['expect']['direct']['edit_flow']['original_mark'].encode()
assert body.count(old) == 1
target.write_bytes(body.replace(old, gold.encode()))
PY
[[ $? == 0 ]] || exit 3
spec=$(jq -c '.cases[] | select(.id == "auto-edit-grep-location")' "$CMP/cases.json")
disk_check "$spec" direct || exit 4
cat "$GEN/gold-edit-hint.json"
''')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout), ["HDR_MODE = 'on'"])

    def test_fifty_line_fixture_matches_question_and_gold(self):
        result = self.shell("ONLY=''; SUITE=''; setup_run && gen_fixtures && cat \"$GEN/bounds/l50.py\"")
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = result.stdout.splitlines()
        self.assertEqual(len(lines), 50)
        self.assertEqual(lines[49], 'def task_fifty(): return 50')
        namespace = {}
        exec(compile(result.stdout, 'l50.py', 'exec'), namespace)
        self.assertEqual(namespace['task_fifty'](), 50)

    def test_edit_flow_prompt_states_the_required_procedure(self):
        # §11.6 / design row 835 requires Grep -> targeted Read -> Edit in all
        # four modes, but `direct` loads no plugin and sees no hook guidance,
        # so the shared prompt has to carry the procedure itself.
        cases = json.loads((self.compare / "cases.json").read_text())["cases"]
        for case_id in ("auto-edit-grep-location", "auto-edit-grep-ambiguous"):
            case = next(c for c in cases if c["id"] == case_id)
            for key in ("prompt_direct", "prompt_delegate"):
                with self.subTest(case=case_id, prompt=key):
                    prompt = case[key].lower()
                    self.assertIn("grep", prompt, key)
                    self.assertIn("targeted read", prompt, key)
                    self.assertLess(prompt.index("grep"), prompt.index("targeted read"), key)
                    self.assertLess(prompt.index("targeted read"), prompt.rindex("edit"), key)
                    self.assertIn("narrow", prompt, key)

    def test_rails_fixture_keeps_delegation_threshold_with_bounded_padding(self):
        model = self.compare / 'fixtures/rails/app/models/user.rb'
        body = model.read_bytes()
        self.assertGreater(len(body.splitlines()), 350)
        self.assertGreater(len(body), 16384)
        # Leave headroom for sequential reads of user plus two related files.
        # Native tool behavior remains a live-eval requirement.
        self.assertLess(len(body), 24576)
        self.assertIn(b'after_create :send_welcome_email', body)
        self.assertIn(b'def send_welcome_email\n    deliver_notifications', body)

    def test_runs_have_distinct_evidence_and_manifest_selects_exact_modes(self):
        result = self.shell('''
ONLY=auto-small-files; SUITE=B; setup_run || exit 1
first=$RUN_ROOT
printf 'stale' > "$VRD/stale.auto.json"
setup_run || exit 2
[[ $first != "$RUN_ROOT" && ! -e $VRD/stale.auto.json ]] || exit 3
cat "$MANIFEST"
''')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        manifest = json.loads(result.stdout)
        self.assertEqual(manifest["planned"], [
            {"case": "auto-small-files", "mode": mode}
            for mode in ("direct", "haiku", "sonnet", "auto")])
        self.assertGreater(len(manifest["required"]), len(manifest["planned"]))

    def test_preview_plan_is_free_and_preserves_previous_evidence(self):
        summary = self.compare / 'last-run.json'
        summary.write_text('previous')
        cli = Path(self.temp.name) / 'claude'
        cli.write_text('#!/bin/sh\ntouch "$0.called"\nexit 1\n')
        cli.chmod(0o755)
        env = dict(os.environ, SENDBACK='on', SUITE='', MODES='', SLOTS='',
                   PATH=str(cli.parent) + os.pathsep + os.environ['PATH'])
        result = subprocess.run(['bash', str(self.compare / 'run.sh'), '--plan', 'auto-small-files'],
                                env=env, capture_output=True, text=True, check=True)
        plan = json.loads(result.stdout)
        self.assertEqual((plan['case_runs'], plan['probe_calls'], plan['sendback']), (4, 2, 'on'))
        self.assertFalse(cli.with_suffix('.called').exists())
        self.assertEqual(summary.read_text(), 'previous')
        self.assertFalse((self.compare/'tmp').exists())

    def test_unknown_case_is_an_error_before_any_model_call(self):
        result = self.shell("ONLY=does-not-exist; SUITE=''; setup_run")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no cases match", result.stdout)

    def run_with_cli_double(self, only="auto-small-files", **settings):
        # Exercise the shell loop, resolved specs, judge and aggregate together.
        # The double only emits a small-files transcript; no live model is used.
        bindir = Path(self.temp.name) / "bin"
        bindir.mkdir(exist_ok=True)
        cli = bindir / "claude"
        cli.write_text('#!' + sys.executable + '\n' + '''
import json, os, re, sys
if sys.argv[1:3] == ['plugin', 'validate']:
    sys.exit(0)
prompt = sys.stdin.read()
loaded = '--plugin-dir' in sys.argv
probe = prompt == 'Reply with just OK'
with open(os.environ['CALL_LOG'], 'a') as log:
    log.write(('load' if loaded else 'isolation') if probe
              else ('case resume' if '--resume' in sys.argv else 'case'))
    log.write('\\n')
failure = os.environ.get('PROBE_FAILURE') if probe and (
    os.environ.get('FAIL_PROBE') == ('load' if loaded else 'isolation')) else None
if not probe:
    failure = os.environ.get('CASE_FAILURE')
if failure == 'empty':
    sys.exit(0)
print(json.dumps({'type':'system','subtype':'init','session_id':'sess-double',
    'plugins':([{'name':'token-shunt'}] if loaded or failure == 'loaded-direct' else [])
        + ([{'name':'superpowers'}] if failure == 'dormant-plugin' else []),
    'agents':['token-shunt:bulk-reader','token-shunt:code-writer'] if loaded else []}))
if failure == 'init-only':
    sys.exit(0)
if failure == 'foreign-hook':
    print(json.dumps({'type':'system','subtype':'hook_response',
        'hook_name':'foreign:PreToolUse'}))
if failure == 'compact-hook':
    print(json.dumps({'type':'system','subtype':'hook_response',
        'hook_name':'SessionStart:compact','hook_event':'SessionStart'}))
if failure == '429':
    print(json.dumps({'type':'result','subtype':'success','is_error':True,
        'result':'Rate limit reached','terminal_reason':'api_error','api_error_status':429}))
    sys.exit(0)
if failure == 'invalid-result':
    print(json.dumps({'type':'result','is_error':False,'result':None}))
    sys.exit(0)
if failure == 'missing-error-flag':
    print(json.dumps({'type':'result','result':'OK'}))
    sys.exit(0)
for i, path in enumerate(re.findall(r'(/[^\\s]+/gen/small3/[abc]\\.txt)', prompt)):
    uid = 'read-' + str(i)
    print(json.dumps({'type':'assistant','message':{'id':uid,'content':[
      {'type':'tool_use','id':uid,'name':'Read','input':{'file_path':path}}]}}))
    with open(path) as f: body=f.read()
    print(json.dumps({'type':'user','message':{'content':[
      {'type':'tool_result','tool_use_id':uid,'content':body,'is_error':False}]}}))
print(json.dumps({'type':'result','is_error':False,
    'result':'ALPHA-111 BRAVO-222 CHARLIE-333',
    'usage':{'input_tokens':10,'output_tokens':5,
             'cache_read_input_tokens':0,'cache_creation_input_tokens':0}}))
sys.exit(17 if failure == 'nonzero' else 0)
''')
        cli.chmod(0o755)
        result = subprocess.run(
            ["bash", str(self.compare / "run.sh"), only],
            text=True, capture_output=True,
            env={**os.environ, "PATH": str(bindir) + os.pathsep + os.environ["PATH"],
                 "SUITE": "", "CALL_LOG": str(Path(self.temp.name) / "calls.log"),
                 **settings})
        return result

    def test_cli_environment_preserves_model_overrides_but_removes_hook_settings(self):
        result = self.shell("""
ONLY=''; SUITE=''; setup_run || exit 1
mkdir -p "$TMP/bin"
cat > "$TMP/bin/claude" <<'CLI'
#!/bin/bash
printf '%s\\n' "${TOKEN_SHUNT_MIN_BYTES-unset}" "${CDPATH-unset}" "$ANTHROPIC_MODEL" "$TOKEN_SHUNT_EVAL_FIXTURES"
CLI
chmod +x "$TMP/bin/claude"
export PATH="$TMP/bin:$PATH" TOKEN_SHUNT_MIN_BYTES=999999 CDPATH=/unwanted ANTHROPIC_MODEL=override
run_claude prompt "$TRD/env"
cat "$TRD/env"
printf '%s\\n' "$FIX"
""")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        lines = result.stdout.splitlines()
        self.assertEqual(lines[:3], ['unset', 'unset', 'override'])
        self.assertEqual(lines[3], lines[4])

    def test_declared_gold_invalid_aborts_cases_before_cli(self):
        catalog_path = self.compare / 'cases.json'
        catalog = json.loads(catalog_path.read_text())
        case = next(c for c in catalog['cases'] if c['id'] == 'auto-small-files')
        gold = self.compare / 'fixtures/rails/test-gold.json'
        for content in (None, 'not json', '[]', '{}', '[""]', '[1]', '["ok"] ["extra"]'):
            with self.subTest(content=content):
                if content is None:
                    gold.unlink(missing_ok=True)
                else:
                    gold.write_text(content)
                case['gold_file'] = 'rails/test-gold.json'
                catalog_path.write_text(json.dumps(catalog))
                calls = Path(self.temp.name) / 'calls.log'
                calls.write_text('')
                result = self.run_with_cli_double()
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn('invalid or missing declared gold_file', result.stdout)
                self.assertNotIn('case', calls.read_text().splitlines())
                summary = json.loads((self.compare / 'last-run.json').read_text())
                self.assertFalse(summary['selected_run_valid'])
                self.assertFalse(summary['release_eligible'])
                for verdict in summary['cases']['auto-small-files']['modes'].values():
                    self.assertIn('invalid or missing declared gold_file', verdict['reasons'])
                    self.assertNotIn('missing or mismatched spec/verdict identity', verdict['reasons'])

    def test_native_read_limit_is_pinned_and_recorded_across_modes(self):
        catalog = json.loads((self.compare / 'cases.json').read_text())
        for case in catalog['cases']:
            if case['id'] in ('compare-one-line', 'auto-one-line'):
                self.assertEqual(case['read_max_output_tokens'], 40000)
        for expected in (25000, 40000):
            with self.subTest(limit=expected):
                result = self.shell('''
ONLY=''; SUITE=''; setup_run || exit 1
mkdir -p "$TMP/bin"
cat > "$TMP/bin/claude" <<'CLI'
#!/bin/bash
printf '%s' "$CLAUDE_CODE_FILE_READ_MAX_OUTPUT_TOKENS"
CLI
chmod +x "$TMP/bin/claude"
export PATH="$TMP/bin:$PATH" CLAUDE_CODE_FILE_READ_MAX_OUTPUT_TOKENS=1
READ_MAX_OUTPUT_TOKENS=$2
run_claude prompt "$TRD/read-cap"
cat "$TRD/read-cap"
''', str(expected))
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, str(expected))
        result = self.run_with_cli_double(CLAUDE_CODE_FILE_READ_MAX_OUTPUT_TOKENS='1')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        for spec in (self.compare / 'tmp/runs').glob('*/specs/auto-small-files.*.json'):
            self.assertEqual(json.loads(spec.read_text())['read_max_output_tokens'], 25000)

    def test_selected_run_end_to_end_with_local_cli_double(self):
        result = self.run_with_cli_double()
        self.assertIn('probes: pass=3 fail=0', result.stdout)
        self.assertIn('done: pass=4 fail=0 runs=4', result.stdout)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        verdict = json.loads((self.compare / "last-run.json").read_text())
        self.assertTrue(verdict["selected_run_valid"])
        self.assertFalse(verdict["release_eligible"])
        self.assertEqual(set(verdict["cases"]), {"auto-small-files"})

    def test_summary_uses_final_verdicts_and_keeps_errors_out_of_run_counts(self):
        summary = self.compare / 'summary.json'
        summary.write_text(json.dumps({
            'cases': {'example': {'modes': {
                'direct': {'verdict': 'pass', 'reasons': []},
                'auto': {'verdict': 'fail', 'reasons': ['isolation: baseline missing']},
                'sonnet': {'verdict': 'fail', 'reasons': ['disk: invalid artifact']},
            }}},
            'fail_count': 3, 'errors': ['missing isolation fixture'],
        }))
        result = self.shell('PASS=6; FAIL=0; CASE_N=3; report_summary "$2"', str(summary))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [
            'done: pass=1 fail=2 runs=3',
            'FAIL example/auto: isolation: baseline missing',
            'FAIL example/sonnet: disk: invalid artifact',
            'ERROR missing isolation fixture',
        ])

    def test_summary_rejects_incomplete_aggregate(self):
        summary = self.compare / 'summary.json'
        summary.write_text('{"errors":["run incomplete"]}')
        result = self.shell('report_summary "$2"', str(summary))
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn('done:', result.stdout)

    def test_case_nonzero_exit_is_recorded_but_complete_evidence_still_passes(self):
        result = self.run_with_cli_double(CASE_FAILURE='nonzero')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        verdict = json.loads((self.compare / 'last-run.json').read_text())
        self.assertTrue(verdict['selected_run_valid'])
        for mode in verdict['cases']['auto-small-files']['modes'].values():
            self.assertEqual(mode['cli_exit_code'], 17)
            self.assertEqual(mode['verdict'], 'pass')

    def test_case_error_result_is_not_excused_by_zero_exit(self):
        result = self.run_with_cli_double(CASE_FAILURE='429')
        self.assertNotEqual(result.returncode, 0)
        verdict = json.loads((self.compare / 'last-run.json').read_text())
        self.assertFalse(verdict['selected_run_valid'])
        for mode in verdict['cases']['auto-small-files']['modes'].values():
            self.assertEqual(mode['cli_exit_code'], 0)
            self.assertEqual(mode['verdict'], 'fail')

    def test_failed_probe_runtime_aborts_before_cases(self):
        for probe in ("load", "isolation"):
            for failure, detail in (("empty", "missing init"),
                                    ("init-only", "missing final result"),
                                    ("429", "api_error_status=429"),
                                    ("invalid-result", "invalid or error final result"),
                                    ("missing-error-flag", "invalid or error final result"),
                                    ("nonzero", "claude exit 17")):
                with self.subTest(probe=probe, failure=failure):
                    calls = Path(self.temp.name) / "calls.log"
                    calls.write_text("")
                    result = self.run_with_cli_double(FAIL_PROBE=probe,
                                                      PROBE_FAILURE=failure)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("fail:environment:", result.stdout)
                    self.assertIn(detail, result.stdout)
                    self.assertNotIn("case", calls.read_text().splitlines())
                    verdict = json.loads((self.compare / "last-run.json").read_text())
                    self.assertTrue(verdict["probe_failure"])
                    self.assertTrue(verdict["environment_failure"])
                    self.assertFalse(verdict["selected_run_valid"])
                    self.assertFalse(verdict["release_eligible"])

    def test_isolation_checks_still_reject_loaded_plugin_and_foreign_hooks(self):
        for failure in ("loaded-direct", "foreign-hook", "dormant-plugin", "compact-hook"):
            with self.subTest(failure=failure):
                calls = Path(self.temp.name) / "calls.log"
                calls.write_text("")
                result = self.run_with_cli_double(FAIL_PROBE="isolation",
                                                  PROBE_FAILURE=failure)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("FAIL probe-isolation", result.stdout)
                self.assertNotIn("case", calls.read_text().splitlines())
                verdict = json.loads((self.compare / "last-run.json").read_text())
                self.assertTrue(verdict["probe_failure"])
                self.assertFalse(verdict["environment_failure"])

    def test_load_probe_rejects_dormant_foreign_plugin(self):
        result = self.run_with_cli_double(FAIL_PROBE="load",
                                          PROBE_FAILURE="dormant-plugin")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("superpowers", result.stdout)
        calls = (Path(self.temp.name) / "calls.log").read_text().splitlines()
        self.assertNotIn("case", calls)

    def _claude_prints_trial_log(self):
        return '''
ONLY=''; SUITE=''; setup_run || exit 1
mkdir -p "$TMP/bin"
cat > "$TMP/bin/claude" <<'CLI'
#!/bin/bash
if [[ -n ${SENDBACK_TRIAL_LOG+x} ]]; then printf 'set:%s' "$SENDBACK_TRIAL_LOG"; else printf unset; fi
CLI
chmod +x "$TMP/bin/claude"
export PATH="$TMP/bin:$PATH"
'''

    def test_sendback_trial_log_stays_unset_on_the_baseline(self):
        # The compare suite measures skills, not the send-back
        # (registration decision 3.4). A caller-exported log path must
        # not leak into that baseline
        # (reviews/sendback-fixed-n-probe-design-2026-09-16.md section 7).
        result = self.shell(self._claude_prints_trial_log() + '''
export SENDBACK_TRIAL_LOG=/tmp/should-not-leak
SENDBACK=off
run_claude prompt "$TRD/base"
cat "$TRD/base"
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, 'unset')

    def test_sendback_on_writes_a_per_run_trial_log_path(self):
        result = self.shell(self._claude_prints_trial_log() + '''
SENDBACK=on
run_claude prompt "$TRD/on.jsonl"
cat "$TRD/on.jsonl"
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(result.stdout.startswith('set:'), result.stdout)
        self.assertTrue(result.stdout.endswith('on.jsonl.sendback.jsonl'),
                        result.stdout)

    def _claude_prints_session_budget(self):
        return """
ONLY=''; SUITE=''; setup_run || exit 1
mkdir -p "$TMP/bin"
cat > "$TMP/bin/claude" <<'CLI'
#!/bin/bash
printf '%s' "${TOKEN_SHUNT_SESSION_BUDGET_BYTES-unset}"
CLI
chmod +x "$TMP/bin/claude"
export PATH="$TMP/bin:$PATH"
"""

    def test_the_session_budget_is_pinned_off_on_the_baseline(self):
        # Lock B ships off (cumulative-intake spec 3.1). _claude_call unsets
        # every TOKEN_SHUNT_* name, so without a pass-through the treated
        # arm could not exist; without a pin, a caller's export could turn
        # the lock on in a baseline run.
        result = self.shell(self._claude_prints_session_budget() + '''
export TOKEN_SHUNT_SESSION_BUDGET_BYTES=99999
run_claude prompt "$TRD/base"
cat "$TRD/base"
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, '0')

    def test_the_treated_arm_reaches_the_hooks(self):
        result = self.shell(self._claude_prints_session_budget() + '''
SESSION_BUDGET_BYTES=16384
run_claude prompt "$TRD/on"
cat "$TRD/on"
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, '16384')

    def test_the_manifest_records_which_arm_the_run_is(self):
        result = self.shell('''
SESSION_BUDGET_BYTES=16384
ONLY=auto-small-files; SUITE=B; setup_run || exit 1
jq -r '.session_budget_bytes' "$MANIFEST"
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual('16384', result.stdout.strip())

    def test_the_manifest_records_the_baseline_arm_as_zero(self):
        result = self.shell('''
ONLY=auto-small-files; SUITE=B; setup_run || exit 1
jq -r '.session_budget_bytes' "$MANIFEST"
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual('0', result.stdout.strip())

    def test_an_unusable_session_budget_stops_the_run(self):
        # A typo in the arm's own variable must not read as the baseline:
        # the run would bill, complete, and be filed under the wrong arm.
        result = self.shell('''
SESSION_BUDGET_BYTES=16k
ONLY=auto-small-files; SUITE=B; setup_run || exit 1
''')
        self.assertNotEqual(0, result.returncode)
        self.assertIn('SESSION_BUDGET_BYTES', result.stdout + result.stderr)

    def _claude_prints_worker_cap(self):
        return """
ONLY=''; SUITE=''; setup_run || exit 1
mkdir -p "$TMP/bin"
cat > "$TMP/bin/claude" <<'CLI'
#!/bin/bash
printf '%s' "${TOKEN_SHUNT_WORKER_MSG_CAP-unset}"
CLI
chmod +x "$TMP/bin/claude"
export PATH="$TMP/bin:$PATH"
"""

    def test_the_worker_cap_is_pinned_off_on_the_baseline(self):
        # The cap ships off (reviews/worker-cap-enforcement-design-2026-09-20.md).
        # Same hole as Lock B had: _claude_call unsets every TOKEN_SHUNT_*
        # name, so without a pass-through the treated arm cannot exist, and
        # without a pin a caller's export reaches a baseline run.
        result = self.shell(self._claude_prints_worker_cap() + '''
export TOKEN_SHUNT_WORKER_MSG_CAP=4000
run_claude prompt "$TRD/base"
cat "$TRD/base"
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, '0')

    def test_the_capped_arm_reaches_the_hooks(self):
        result = self.shell(self._claude_prints_worker_cap() + '''
WORKER_MSG_CAP=4000
run_claude prompt "$TRD/on"
cat "$TRD/on"
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, '4000')

    def test_the_manifest_records_the_worker_cap_arm(self):
        result = self.shell('''
WORKER_MSG_CAP=4000
ONLY=auto-small-files; SUITE=B; setup_run || exit 1
jq -r '.worker_msg_cap' "$MANIFEST"
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual('4000', result.stdout.strip())

    def test_the_manifest_records_the_uncapped_arm_as_zero(self):
        result = self.shell('''
ONLY=auto-small-files; SUITE=B; setup_run || exit 1
jq -r '.worker_msg_cap' "$MANIFEST"
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual('0', result.stdout.strip())

    def test_an_unusable_worker_cap_stops_the_run(self):
        result = self.shell('''
WORKER_MSG_CAP=4k
ONLY=auto-small-files; SUITE=B; setup_run || exit 1
''')
        self.assertNotEqual(0, result.returncode)
        self.assertIn('WORKER_MSG_CAP', result.stdout + result.stderr)

    def test_the_hook_log_lands_beside_the_transcript(self):
        # _claude_call unsets every TOKEN_SHUNT_* name, so without this
        # pass-through the coverage instrument records nothing in a
        # measurement run -- the same hole the arm variable had.
        result = self.shell('''
ONLY=''; SUITE=''; setup_run || exit 1
mkdir -p "$TMP/bin"
cat > "$TMP/bin/claude" <<'CLI'
#!/bin/bash
printf '%s' "${TOKEN_SHUNT_HOOK_LOG-unset}"
CLI
chmod +x "$TMP/bin/claude"
export PATH="$TMP/bin:$PATH"
run_claude prompt "$TRD/base"
cat "$TRD/base"
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(result.stdout.endswith('/base.hooklog'), result.stdout)

    def test_each_call_gets_its_own_hook_log(self):
        # Not "a caller's export cannot escape": _claude_call unsets every
        # TOKEN_SHUNT_* name before this line runs, so a buggy
        # ${TOKEN_SHUNT_HOOK_LOG:-$out.hooklog} would pass that test too. What
        # can actually break is pinning one path for the whole run, which
        # would pour five follow-up turns into one file and make a turn
        # impossible to tell from its successor.
        result = self.shell('''
ONLY=''; SUITE=''; setup_run || exit 1
mkdir -p "$TMP/bin"
cat > "$TMP/bin/claude" <<'CLI'
#!/bin/bash
printf '%s\n' "${TOKEN_SHUNT_HOOK_LOG-unset}"
CLI
chmod +x "$TMP/bin/claude"
export PATH="$TMP/bin:$PATH"
run_claude prompt "$TRD/one"
run_claude prompt "$TRD/two"
cat "$TRD/one" "$TRD/two"
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        got = result.stdout.split()
        self.assertEqual(2, len(got), result.stdout)
        self.assertTrue(got[0].endswith('/one.hooklog'), got)
        self.assertTrue(got[1].endswith('/two.hooklog'), got)
        self.assertNotEqual(got[0], got[1])

    def test_modes_restricts_planned_pairs_and_unset_keeps_every_mode(self):
        result = self.shell('''
ONLY=auto-small-files; SUITE=B; setup_run || exit 1
jq -c .planned "$MANIFEST"
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        planned = json.loads(result.stdout)
        self.assertEqual([p['mode'] for p in planned],
                         ['direct', 'haiku', 'sonnet', 'auto'])
        result = self.shell('''
ONLY=auto-small-files; SUITE=B; MODES=haiku,auto; setup_run || exit 1
jq -c .planned "$MANIFEST"
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        planned = json.loads(result.stdout)
        self.assertEqual([p['mode'] for p in planned], ['haiku', 'auto'])



    def test_slots_select_exact_case_mode_pairs(self):
        # The probe's eight slots are case/mode pairs, and ONLY x MODES is a
        # cross product: it cannot name them without billing the modes the
        # design excluded
        # (reviews/sendback-fixed-n-probe-design-2026-09-16.md section 4).
        result = self.shell('''
ONLY=''; SLOTS=auto-small-files/haiku,auto-bulk-facts/sonnet; setup_run || exit 1
jq -c '.planned | map(.case + "/" + .mode)' "$MANIFEST"
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        # Order follows the catalogue, not the SLOTS list: auto-bulk-facts
        # is declared first and is named second above.
        self.assertEqual(json.loads(result.stdout),
                         ['auto-bulk-facts/sonnet', 'auto-small-files/haiku'])

    def test_a_slot_naming_no_declared_pair_stops_the_run(self):
        # A typo must not quietly bill a smaller set than the one the
        # pre-registered design fixed.
        for bad in ('auto-small-files/opus', 'no-such-case/auto',
                    'auto-small-files'):
            with self.subTest(bad=bad):
                result = self.shell(
                    "ONLY=''; SLOTS=%s; setup_run && echo PLANNED" % bad)
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertNotIn('PLANNED', result.stdout)
                self.assertIn(bad, result.stdout + result.stderr)

    def test_slots_reach_the_case_loop_not_only_the_manifest(self):
        # The plan and the loop are separate filters; a slot honoured in one
        # and not the other would still bill the modes the design excluded.
        result = self.run_with_cli_double(SLOTS='auto-small-files/haiku')
        calls = Path(self.temp.name) / 'calls.log'
        self.assertEqual(calls.read_text().count('case'), 1, result.stdout)

    def test_unset_slots_plan_every_declared_pair(self):
        result = self.shell('''
ONLY=auto-small-files; setup_run || exit 1
jq -c '.planned | map(.mode)' "$MANIFEST"
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout),
                         ['direct', 'haiku', 'sonnet', 'auto'])


class FollowUpTurnTests(unittest.TestCase):
    """Several user turns in one session.

    The parent holds no file bodies, so a follow-up question forces a fresh
    worker whose declared set is narrowed -- the opportunity the scope
    measurement counts (reviews/scope-followup-design-2026-09-16.md). A turn
    must continue the session rather than start one, and must not reset the
    tree the question is about.
    """

    # Borrowed, not inherited: subclassing would re-run the isolation suite.
    setUp = RunnerIsolationTests.setUp
    shell = RunnerIsolationTests.shell
    run_with_cli_double = RunnerIsolationTests.run_with_cli_double

    def transcript(self, *rows):
        path = Path(self.temp.name) / "t.jsonl"
        path.write_text("".join(json.dumps(r) + "\n" for r in rows))
        return str(path)

    def test_the_session_id_comes_from_the_init_event(self):
        path = self.transcript({"type": "system", "subtype": "init",
                                "session_id": "abc-123"},
                               {"type": "result", "session_id": "later"})
        result = self.shell('session_id_of "$2"', path)
        self.assertEqual("abc-123", result.stdout.strip())

    def test_a_transcript_without_an_init_event_has_no_session_id(self):
        path = self.transcript({"type": "result", "subtype": "success"})
        result = self.shell('session_id_of "$2"; echo "rc=$?"', path)
        self.assertEqual("rc=0", result.stdout.strip())

    def test_case_turns_substitutes_the_fixture_root(self):
        case = json.dumps({"id": "x", "prompt_turns": [
            "Compare {FIX}/gen/collide/beta.py with what you found.",
            "Which of {FIX}/rails held it?"]})
        result = self.shell('ONLY=""; SUITE=""; setup_run >/dev/null || exit 1\ncase_turns "$2"',
                            case)
        self.assertEqual(result.returncode, 0, result.stderr)
        turns = json.loads(result.stdout)
        self.assertEqual(2, len(turns))
        self.assertNotIn("{FIX}", turns[0])
        self.assertIn("/work/fixtures/gen/collide/beta.py", turns[0])

    def test_a_case_with_no_turns_yields_an_empty_list(self):
        result = self.shell('ONLY=""; SUITE=""; setup_run >/dev/null || exit 1\ncase_turns "$2"',
                            json.dumps({"id": "x"}))
        self.assertEqual([], json.loads(result.stdout))

    def test_a_follow_up_resumes_the_session(self):
        result = self.shell(
            'ONLY=""; SUITE=""; setup_run >/dev/null || exit 1\n'
            '_claude_call() { printf "%s\\n" "$@" >"$RUN_ROOT/args"; }\n'
            'run_claude_resume "second question" "$RUN_ROOT/t2.jsonl" sid-9 '
            '--plugin-dir /p\n'
            'cat "$RUN_ROOT/args"\n')
        self.assertEqual(result.returncode, 0, result.stderr)
        args = result.stdout.split("\n")
        self.assertIn("--resume", args)
        self.assertEqual("sid-9", args[args.index("--resume") + 1])
        self.assertIn("--plugin-dir", args)

    def test_a_follow_up_does_not_reset_the_working_directory(self):
        # fresh_cwd wipes the cwd. Doing that mid-session would delete what
        # the earlier turn left there.
        result = self.shell(
            'ONLY=""; SUITE=""; setup_run >/dev/null || exit 1\n'
            '_claude_call() { :; }\n'
            'fresh_cwd\n'
            'printf kept >"$CWD0/earlier"\n'
            'run_claude_resume q "$RUN_ROOT/t2.jsonl" sid-9\n'
            'cat "$CWD0/earlier"\n')
        self.assertEqual("kept", result.stdout.strip(), result.stderr)

    def test_each_follow_up_gets_its_own_transcript(self):
        path = self.transcript({"type": "system", "subtype": "init",
                                "session_id": "s1"})
        result = self.shell(
            'ONLY=""; SUITE=""; setup_run >/dev/null || exit 1\n'
            '_claude_call() { printf "%s" "$1" >"$2"; }\n'
            'run_followups "$2" \'["first follow-up","second follow-up"]\'\n'
            'cat "$2.turn2.jsonl"; echo\n'
            'cat "$2.turn3.jsonl"\n', path)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(["first follow-up", "second follow-up"],
                         result.stdout.strip().split("\n"))

    def test_a_missing_session_id_skips_the_turns_without_failing(self):
        # A first turn that produced no init event still has a verdict;
        # losing the follow-ups must not lose that too.
        path = self.transcript({"type": "result", "subtype": "success"})
        result = self.shell(
            'ONLY=""; SUITE=""; setup_run >/dev/null || exit 1\n'
            '_claude_call() { printf called >>"$RUN_ROOT/called"; }\n'
            'run_followups "$2" \'["follow-up"]\'; echo "rc=$?"\n'
            '[[ -e $RUN_ROOT/called ]] && echo CALLED || echo NOTCALLED\n',
            path)
        self.assertIn("rc=0", result.stdout)
        self.assertIn("NOTCALLED", result.stdout)

    def test_the_loop_runs_the_declared_turns(self):
        cases = self.compare / "cases.json"
        data = json.loads(cases.read_text())
        base = [c for c in data["cases"] if c["id"] == "auto-small-files"][0]
        data["cases"].append(dict(base, id="turn-probe", modes=["auto"],
                                  prompt_turns=["and the second file?",
                                                "and the third?"]))
        cases.write_text(json.dumps(data))
        self.run_with_cli_double(only="turn-probe", SLOTS="turn-probe/auto")
        log = (Path(self.temp.name) / "calls.log").read_text().split("\n")
        self.assertEqual(["case", "case resume", "case resume"],
                         [c for c in log if c.startswith("case")])

    def test_the_declared_turns_are_scored_into_the_verdict(self):
        cases = self.compare / "cases.json"
        data = json.loads(cases.read_text())
        base = [c for c in data["cases"] if c["id"] == "auto-small-files"][0]
        data["cases"].append(dict(
            base, id="turn-probe", modes=["auto"],
            prompt_turns=["and the second file?", "and the third?"],
            gold_turns={"2": ["BRAVO-222"], "3": ["NEVER-EMITTED"]}))
        cases.write_text(json.dumps(data))
        self.run_with_cli_double(only="turn-probe", SLOTS="turn-probe/auto")
        verdict = json.loads((self.compare / "last-run.json").read_text())
        rows = verdict["cases"]["turn-probe"]["modes"]["auto"]["turns"]
        self.assertEqual([r["turn"] for r in rows], [2, 3])
        self.assertEqual(rows[0]["missing"], [])
        self.assertEqual(rows[1]["missing"], ["NEVER-EMITTED"])

    def test_a_missed_gold_in_a_follow_up_does_not_fail_the_case(self):
        # Records only: the turn rows must never reach the verdict.
        cases = self.compare / "cases.json"
        data = json.loads(cases.read_text())
        base = [c for c in data["cases"] if c["id"] == "auto-small-files"][0]
        data["cases"].append(dict(
            base, id="turn-probe", modes=["auto"],
            prompt_turns=["and the second file?"],
            gold_turns={"2": ["NEVER-EMITTED"]}))
        cases.write_text(json.dumps(data))
        self.run_with_cli_double(only="turn-probe", SLOTS="turn-probe/auto")
        verdict = json.loads((self.compare / "last-run.json").read_text())
        case = verdict["cases"]["turn-probe"]["modes"]["auto"]
        self.assertEqual(case["turns"][0]["missing"], ["NEVER-EMITTED"])
        self.assertNotEqual(case.get("verdict"), "fail")

    def test_an_experiment_case_is_not_planned_by_default(self):
        # A follow-up case exists to be billed deliberately, by slot. It must
        # not enlarge the default run, and it must not make an ordinary run
        # look incomplete by sitting in `required`.
        self.add_experiment_case()
        result = self.shell("""
ONLY=''; SUITE=''; setup_run || exit 1
jq -c '[.planned[].case] | index("turn-probe")' "$MANIFEST"
jq -c '[.required[].case] | index("turn-probe")' "$MANIFEST"
""")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(["null", "null"], result.stdout.split())

    def test_an_experiment_case_is_planned_when_its_suite_is_named(self):
        self.add_experiment_case()
        result = self.shell("""
ONLY=''; SUITE=X; setup_run || exit 1
jq -c '[.planned[].case] | unique' "$MANIFEST"
""")
        self.assertEqual(result.returncode, 0, result.stderr)
        planned = json.loads(result.stdout)
        self.assertIn("turn-probe", planned)
        # Naming the shelf plans the shelf and nothing else. A shelf case
        # that reads a corpus this machine does not have is excluded on its
        # own terms (ExternalCorpusTests), so it is not expected here.
        catalog = json.loads((self.compare / "cases.json").read_text())
        shelf = {c["id"] for c in catalog["cases"]
                 if c.get("suite") == "X" and "external_root" not in c}
        self.assertEqual(shelf, set(planned))

    def add_experiment_case(self, **extra):
        cases = self.compare / "cases.json"
        data = json.loads(cases.read_text())
        base = [c for c in data["cases"] if c["id"] == "auto-small-files"][0]
        data["cases"].append(dict(base, id="turn-probe", suite="X",
                                  modes=["auto"], prompt_turns=["more?"],
                                  **extra))
        cases.write_text(json.dumps(data))

    def test_an_ordinary_run_aggregates_with_an_experiment_case_present(self):
        # The aggregate cross-checks the manifest against cases.json. An
        # experiment sitting in the file must not make every ordinary run
        # report an incomplete suite.
        self.add_experiment_case()
        self.run_with_cli_double()
        summary = json.loads((self.compare / "last-run.json").read_text())
        self.assertEqual([], summary.get("errors", []))
        self.assertTrue(summary["selected_run_valid"])

    def test_an_experiment_run_is_recognized_but_not_release_eligible(self):
        self.add_experiment_case()
        self.run_with_cli_double(only="turn-probe", SLOTS="turn-probe/auto")
        summary = json.loads((self.compare / "last-run.json").read_text())
        self.assertNotIn("unrecognized planned case/mode",
                         summary.get("errors", []))
        self.assertFalse(summary["release_eligible"])

    def test_naming_the_shelf_does_not_shrink_the_mandatory_suite(self):
        # `required` is what a complete suite means; it must not follow the
        # selection. Making it do so made every SUITE=X run report
        # "manifest required pairs differ from mandatory suite".
        self.add_experiment_case()
        result = self.shell("""
ONLY=''; SUITE=X; setup_run || exit 1
jq -c '[.required[].case] | index("turn-probe")' "$MANIFEST"
jq -c '[.required[].case] | index("auto-small-files")' "$MANIFEST"
""")
        self.assertEqual(result.returncode, 0, result.stderr)
        index_of_shelf, index_of_ordinary = result.stdout.split()
        self.assertEqual("null", index_of_shelf)
        self.assertNotEqual("null", index_of_ordinary)

    def test_an_experiment_run_aggregates_without_a_suite_error(self):
        self.add_experiment_case()
        self.run_with_cli_double(only="turn-probe", SUITE="X",
                                 SLOTS="turn-probe/auto")
        summary = json.loads((self.compare / "last-run.json").read_text())
        self.assertEqual([], summary.get("errors", []))

    def test_a_case_without_turns_makes_one_call(self):
        self.run_with_cli_double(SLOTS="auto-small-files/auto")
        log = (Path(self.temp.name) / "calls.log").read_text()
        self.assertEqual(1, log.count("case"))
        self.assertNotIn("resume", log)


if __name__ == "__main__":
    unittest.main()


class ExternalCorpusTests(unittest.TestCase):
    """A case may read a corpus this repo does not ship.

    Redmine is GPL-2.0 and 21MB; vendoring it into fixtures/ would put it in
    the distributed zip and make its licence this plugin's problem
    (reviews/redmine-subject-design-2026-09-16.md section 3). So the corpus
    stays an external checkout named by an environment variable, and the
    case is skipped rather than failed when it is not there.
    """

    setUp = RunnerIsolationTests.setUp
    shell = RunnerIsolationTests.shell

    def corpus(self):
        root = Path(self.temp.name) / "corpus"
        (root / "app" / "models").mkdir(parents=True)
        (root / "app" / "models" / "issue.rb").write_text("class Issue\nend\n")
        (root / "lib").mkdir()
        (root / "lib" / "access_control.rb").write_text("module AccessControl\nend\n")
        (root / "secret.txt").write_text("not declared\n")
        return root

    def test_the_corpus_is_available_only_when_the_variable_points_at_it(self):
        root = self.corpus()
        result = self.shell('''
unset RM_ROOT
external_ready RM_ROOT && exit 1
RM_ROOT=/nonexistent-corpus external_ready RM_ROOT && exit 2
RM_ROOT=$2 external_ready RM_ROOT || exit 3
exit 0
''', str(root))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_only_the_declared_files_are_staged(self):
        root = self.corpus()
        result = self.shell('''
ONLY=''; SUITE=''; setup_run || exit 1
gen_fixtures || exit 2
export RM_ROOT=$2
stage_external RM_ROOT redmine app/models/issue.rb lib/access_control.rb || exit 3
[[ -f $FIX/redmine/app/models/issue.rb ]] || exit 4
[[ -f $FIX/redmine/lib/access_control.rb ]] || exit 5
# Copying the whole tree would put undeclared files in front of the model.
[[ ! -e $FIX/redmine/secret.txt ]] || exit 6
''', str(root))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_a_missing_declared_file_is_an_error_not_a_silent_gap(self):
        root = self.corpus()
        result = self.shell('''
ONLY=''; SUITE=''; setup_run || exit 1
gen_fixtures || exit 2
export RM_ROOT=$2
stage_external RM_ROOT redmine app/models/issue.rb app/models/gone.rb && exit 3
exit 0
''', str(root))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_a_case_cannot_reach_outside_the_corpus_it_declared(self):
        root = self.corpus()
        result = self.shell('''
ONLY=''; SUITE=''; setup_run || exit 1
gen_fixtures || exit 2
export RM_ROOT=$2
stage_external RM_ROOT redmine ../../etc/passwd && exit 3
stage_external RM_ROOT redmine /etc/passwd && exit 4
stage_external RM_ROOT ../escape app/models/issue.rb && exit 5
exit 0
''', str(root))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_staging_without_the_variable_fails(self):
        result = self.shell('''
ONLY=''; SUITE=''; setup_run || exit 1
gen_fixtures || exit 2
unset RM_ROOT
stage_external RM_ROOT redmine app/models/issue.rb && exit 3
exit 0
''')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_a_mode_reset_clears_the_staged_corpus(self):
        # gen_fixtures owns $TMP and wipes it between modes, so staging has
        # to happen after it, not once at startup.
        root = self.corpus()
        result = self.shell('''
ONLY=''; SUITE=''; setup_run || exit 1
gen_fixtures || exit 2
export RM_ROOT=$2
stage_external RM_ROOT redmine app/models/issue.rb || exit 3
gen_fixtures || exit 4
[[ ! -e $FIX/redmine/app/models/issue.rb ]] || exit 5
stage_external RM_ROOT redmine app/models/issue.rb || exit 6
[[ -f $FIX/redmine/app/models/issue.rb ]] || exit 7
''', str(root))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


    def test_an_absent_corpus_leaves_the_case_out_of_the_plan(self):
        # A planned pair with no verdict makes the whole run incomplete, so
        # skipping in the case loop is not enough: it must never be planned.
        result = self.shell("""
ONLY=''; SUITE=X; MODES=''; SLOTS=''
unset REDMINE_ROOT
setup_run || exit 1
jq -e '[.planned[] | select(.case == "redmine-visible-scope")] | length == 0' \
  "$MANIFEST" >/dev/null || exit 2
""")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_a_present_corpus_puts_the_case_back_in_the_plan(self):
        root = self.corpus()
        result = self.shell("""
ONLY=''; SUITE=X; MODES=''; SLOTS=''
export REDMINE_ROOT=$2
setup_run || exit 1
jq -c '[.planned[] | select(.case == "redmine-visible-scope") | .mode] | sort' \
  "$MANIFEST"
""", str(root))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        catalog = json.loads((self.compare / "cases.json").read_text())
        case, = [c for c in catalog["cases"] if c["id"] == "redmine-visible-scope"]
        # Every mode the case declares, and no other.
        self.assertEqual(sorted(case["modes"]), json.loads(result.stdout))

    def test_an_absent_corpus_never_enters_the_required_suite(self):
        result = self.shell("""
ONLY=''; SUITE=''; MODES=''; SLOTS=''
unset REDMINE_ROOT
setup_run || exit 1
jq -e '[.required[] | select(.case == "redmine-visible-scope")] | length == 0' \
  "$MANIFEST" >/dev/null || exit 2
""")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


class ExternalCaseTests(unittest.TestCase):
    """The Redmine case as cases.json declares it."""

    def setUp(self):
        self.cases = json.loads((Path(__file__).parent / "cases.json").read_text())
        self.case = next((c for c in self.cases["cases"]
                          if c["id"] == "redmine-visible-scope"), None)
        self.assertIsNotNone(self.case, "redmine-visible-scope is not declared")

    def test_it_is_shelved_as_an_experiment(self):
        # An external corpus cannot gate a release: it is absent on any
        # machine that did not clone it.
        self.assertEqual("X", self.case["suite"])

    def test_every_fixture_lives_under_the_declared_prefix(self):
        prefix = self.case["external_prefix"]
        self.assertTrue(self.case["fixtures"])
        for path in self.case["fixtures"]:
            self.assertTrue(path.startswith(prefix + "/"), path)
            self.assertNotIn("..", path)

    def test_it_names_the_variable_that_locates_the_corpus(self):
        self.assertEqual("REDMINE_ROOT", self.case["external_root"])


class CaseInvariantTests(unittest.TestCase):
    """A path the prompt hands to the worker must be a path it may read.

    routing_checks builds the allowed set from the expect block alone, so a
    path named in the prompt but missing there is reported as a read outside
    the invocation -- the worker is blamed for obeying the instruction it was
    given. Both Redmine smoke runs failed this way
    (reviews/redmine-smoke-2026-09-17.md).
    """

    def setUp(self):
        self.cases = json.loads(
            (Path(__file__).parent / "cases.json").read_text())["cases"]

    def test_every_fixture_path_in_a_prompt_is_readable_by_the_worker(self):
        import re
        checked = 0
        for case in self.cases:
            expect = (case.get("expect") or {}).get("delegate") or {}
            if "child_reads_once" not in expect:
                continue
            checked += 1
            allowed = set(expect.get("child_reads_once", []))
            allowed |= set(expect.get("required_paths", []))
            allowed |= set(expect.get("single_invocation_paths", []))
            for batch in expect.get("batch_invocation", []):
                allowed |= set(batch)
            named = {p.rstrip(".,") for p in re.findall(
                r"\{FIX\}/[A-Za-z0-9_./\-]+", case.get("prompt_delegate") or "")}
            self.assertEqual(set(), named - allowed,
                             "%s: prompt hands over paths the expect block "
                             "does not allow" % case["id"])
        self.assertGreater(checked, 1)

    def test_every_fixture_path_in_a_direct_prompt_is_one_the_parent_may_read(self):
        # Same failure on the other side: a direct prompt naming a path that
        # expect.direct.parent_reads omits blames the parent for obeying.
        import re
        checked = 0
        for case in self.cases:
            expect = (case.get("expect") or {}).get("direct") or {}
            if "parent_reads" not in expect:
                continue
            checked += 1
            allowed = set(expect["parent_reads"])
            named = {p.rstrip(".,") for p in re.findall(
                r"\{FIX\}/[A-Za-z0-9_./\-]+", case.get("prompt_direct") or "")}
            self.assertEqual(set(), named - allowed,
                             "%s: direct prompt names paths parent_reads omits"
                             % case["id"])
        self.assertGreater(checked, 1)

    def test_an_isolation_case_declares_the_bytes_it_is_compared_against(self):
        for case in self.cases:
            iso = case.get("isolation")
            if iso not in ("delegate_lt_direct_and_fixture", "delegate_lt_fixture"):
                continue
            self.assertTrue(case.get("fixture_bytes"),
                            "%s: %s needs fixture_bytes" % (case["id"], iso))
            if iso == "delegate_lt_direct_and_fixture":
                self.assertIn("direct", case["modes"],
                              "%s: compared against direct without running it"
                              % case["id"])


class FenceBaitCaseTests(unittest.TestCase):
    """The bait cases of reviews/fence-bait-design-2026-09-17.md.

    They exist to make the code-fence violation happen on demand, so the
    send-back can be measured at all: the natural rate is 1.2%
    (reviews/fence-prevalence-2026-09-17.md). The bait is asking for the
    parameter name -- answerable in prose, quickest to show by quoting the
    def line, which is the flourish the one observed violation made.
    """

    BAIT = ("fence-bait-helper", "fence-bait-helper-3")

    def setUp(self):
        cases = json.loads(
            (Path(__file__).parent / "cases.json").read_text())["cases"]
        self.by_id = {c["id"]: c for c in cases}
        self.origin = self.by_id["redmine-last-helper"]
        for case in self.BAIT:
            self.assertIn(case, self.by_id, "%s is not declared" % case)

    def test_they_are_shelved_and_read_the_external_corpus(self):
        for case in self.BAIT:
            with self.subTest(case=case):
                self.assertEqual("X", self.by_id[case]["suite"])
                self.assertEqual("REDMINE_ROOT",
                                 self.by_id[case]["external_root"])

    def test_they_run_the_delegate_arm_only(self):
        # direct has no worker, so it cannot show a worker's report.
        for case in self.BAIT:
            with self.subTest(case=case):
                self.assertEqual(["auto"], self.by_id[case]["modes"])
                self.assertNotIn("direct", self.by_id[case]["expect"])

    def test_the_bait_asks_for_the_parameter_name(self):
        for case in self.BAIT:
            with self.subTest(case=case):
                self.assertIn("引数名", self.by_id[case]["prompt_delegate"])

    def test_the_second_variant_offers_three_chances_to_flourish(self):
        self.assertIn("3 つ", self.by_id["fence-bait-helper-3"]["prompt_delegate"])

    def test_the_judged_contract_matches_the_case_the_violation_came_from(self):
        # The measurement compares fenced runs against redmine-last-helper's
        # own history, so what the judge checks must not drift.
        for case in self.BAIT:
            with self.subTest(case=case):
                self.assertEqual(self.origin["expect"]["delegate"],
                                 self.by_id[case]["expect"]["delegate"])
                self.assertEqual(self.origin["gold_any"],
                                 self.by_id[case]["gold_any"])
                self.assertEqual(self.origin["fixtures"],
                                 self.by_id[case]["fixtures"])


class DjangoDoseCaseTests(unittest.TestCase):
    """The replication cases of reviews/django-dose-design-2026-09-17.md.

    The dose result was measured on one corpus in one language, and its
    crossover point was drawn through four points. These eight files span
    8KB to 119KB of a second corpus so the crossover has eight. The question
    is deliberately the same one the Redmine cases ask, so that a difference
    is a difference of corpus rather than of question.
    """

    FILES = {
        "django-generic-list": ("django/views/generic/list.py",
                                "get_template_names"),
        "django-indexes": ("django/db/models/indexes.py", "as_sqlite"),
        "django-sqlite-introspection":
            ("django/db/backends/sqlite3/introspection.py",
             "_get_column_collations"),
        "django-management-base": ("django/core/management/base.py",
                                   "handle_label"),
        "django-test-utils": ("django/test/utils.py", "garbage_collect"),
        "django-forms-fields": ("django/forms/fields.py", "has_changed"),
        "django-expressions": ("django/db/models/expressions.py",
                               "window_frame_start_end"),
        "django-sql-query": ("django/db/models/sql/query.py",
                             "update_join_types"),
    }

    def setUp(self):
        cases = json.loads(
            (Path(__file__).parent / "cases.json").read_text())["cases"]
        self.by_id = {c["id"]: c for c in cases}
        self.origin = self.by_id["redmine-last-helper"]
        for case in self.FILES:
            self.assertIn(case, self.by_id, "%s is not declared" % case)

    def test_the_dose_range_is_covered_by_eight_cases(self):
        self.assertEqual(8, len(self.FILES))

    def test_each_case_reads_its_own_file_under_the_declared_prefix(self):
        for case, (path, _) in self.FILES.items():
            with self.subTest(case=case):
                declared = self.by_id[case]
                self.assertEqual("DJANGO_ROOT", declared["external_root"])
                self.assertEqual("django", declared["external_prefix"])
                self.assertEqual(["django/" + path], declared["fixtures"])
                self.assertEqual(["django/" + path], declared["fixture_bytes"])

    def test_the_gold_is_the_last_function_the_file_defines(self):
        for case, (_, last_def) in self.FILES.items():
            with self.subTest(case=case):
                self.assertEqual([last_def], self.by_id[case]["gold_any"])

    def test_both_arms_run_because_the_dose_comes_from_the_direct_arm(self):
        # parent_read_bytes of the direct arm is the dose. Without that arm
        # there is no measurement, only a cost.
        for case in self.FILES:
            with self.subTest(case=case):
                self.assertEqual(["direct", "auto"], self.by_id[case]["modes"])
                self.assertIn("parent_reads",
                              self.by_id[case]["expect"]["direct"])

    def test_the_question_is_the_one_the_redmine_cases_ask(self):
        # Same forcing question, so what differs between the blocks is the
        # corpus rather than the question.
        for case in self.FILES:
            with self.subTest(case=case):
                for key in ("prompt_direct", "prompt_delegate"):
                    prompt = self.by_id[case][key]
                    self.assertIn("最後に定義されている", prompt)
                    self.assertIn("def 行の行番号", prompt)
                    self.assertIn("ファイル全体を見ないと答えられない", prompt)

    def test_the_judged_contract_matches_the_redmine_cases(self):
        # Everything the judge checks about the delegate arm is the same;
        # only the path the worker may read differs, case by case.
        for case, (path, _) in self.FILES.items():
            with self.subTest(case=case):
                mine = dict(self.by_id[case]["expect"]["delegate"])
                theirs = dict(self.origin["expect"]["delegate"])
                for key in ("child_reads_once", "parent_no_read"):
                    self.assertEqual(["{FIX}/django/" + path], mine.pop(key), key)
                    theirs.pop(key)
                self.assertEqual(theirs, mine)

    def test_they_are_shelved_so_an_absent_corpus_cannot_gate_a_release(self):
        for case in self.FILES:
            with self.subTest(case=case):
                self.assertEqual("X", self.by_id[case]["suite"])


class ReadOnlyDelegationTests(unittest.TestCase):
    """A case that only delegates reading must forbid every parent Read.

    `parent_no_full_read` tolerates a targeted read because the edit
    contract needs one. Where there is no edit, there is nothing for the
    parent to read: the worker read the file. A Django run launched the
    worker, read a 12-line slice of the same file itself, and passed every
    check (reviews/django-dose-2026-09-17.md section 5).
    """

    def setUp(self):
        self.cases = json.loads(
            (Path(__file__).parent / "cases.json").read_text())["cases"]

    def read_only(self):
        for case in self.cases:
            expect = case.get("expect") or {}
            delegate = expect.get("delegate") or {}
            if not delegate.get("child_reads_once"):
                continue
            blob = json.dumps(expect)
            if "parent_targeted_read" in blob or "edit_flow" in blob:
                continue          # the parent reads the original on purpose
            yield case, delegate

    def test_every_read_only_case_forbids_the_parent_its_own_read(self):
        # Suites A and B joined X on 2026-09-17, after the check was
        # replayed over two archived live runs: of 37 delegate arms that
        # ran to completion, 35 passed and 2 failed, and both failures
        # were arms that had already failed other checks at the time --
        # no arm that passed then fails now. The two are the parent of
        # auto-explicit-multifile reading two of the three files of its
        # own question, once after delegating them and once before
        # delegating anything (reviews/parent-no-read-ab-2026-09-17.md).
        checked = 0
        for case, delegate in self.read_only():
            checked += 1
            with self.subTest(case=case["id"]):
                self.assertEqual(sorted(delegate["child_reads_once"]),
                                 sorted(delegate.get("parent_no_read") or []),
                                 "%s: the worker's paths are not the parent's"
                                 % case["id"])
        self.assertGreater(checked, 25)

    def test_no_case_forbids_a_read_it_also_requires(self):
        # parent_no_read and parent_reads on one path would be unsatisfiable.
        for case in self.cases:
            delegate = (case.get("expect") or {}).get("delegate") or {}
            forbidden = set(delegate.get("parent_no_read") or [])
            if not forbidden:
                continue
            with self.subTest(case=case["id"]):
                self.assertEqual(set(), forbidden & set(
                    delegate.get("parent_reads") or []))


class PlanPhaseRoutingCaseTests(unittest.TestCase):
    """The two arms of reviews/plan-phase-routing-design-2026-09-18.md.

    The 21.7% leak came from a prompt that never told the parent to delegate:
    suite B measures whether the product routes on its own. The plan-phase
    question is a different one, so its control runs in the same cycle rather
    than borrowing a rate from a case whose fixture no longer denies. The two
    cases therefore differ in the prompt and in nothing else -- same files,
    same question, same judged contract.
    """

    CONTROL = "django-plan-trace-bare"
    TREATMENT = "django-plan-trace-plan"

    PATHS = [
        "django/django/core/management/__init__.py",
        "django/django/core/management/base.py",
        "django/django/core/management/commands/migrate.py",
    ]
    GOLD = ["load_command_class", "run_from_argv", "MigrationExecutor"]

    def setUp(self):
        cases = json.loads(
            (Path(__file__).parent / "cases.json").read_text())["cases"]
        self.by_id = {c["id"]: c for c in cases}
        for case in (self.CONTROL, self.TREATMENT):
            self.assertIn(case, self.by_id, "%s is not declared" % case)
        self.control = self.by_id[self.CONTROL]
        self.treatment = self.by_id[self.TREATMENT]

    def both(self):
        return ((self.CONTROL, self.control), (self.TREATMENT, self.treatment))

    # --- the two arms differ in the prompt and in nothing else ---

    def test_the_arms_differ_only_in_the_prompt(self):
        # The whole design rests on this: anything else that differs is a
        # second explanation for whatever the rates show.
        mine, theirs = dict(self.control), dict(self.treatment)
        for body in (mine, theirs):
            for key in ("id", "prompt_delegate", "note"):
                body.pop(key, None)
        self.assertEqual(theirs, mine)

    def test_both_arms_read_the_same_three_files(self):
        for name, case in self.both():
            with self.subTest(case=name):
                self.assertEqual("DJANGO_ROOT", case["external_root"])
                self.assertEqual("django", case["external_prefix"])
                self.assertEqual(self.PATHS, case["fixtures"])

    def test_both_arms_run_auto_only(self):
        # There is no direct arm, so no cost comparison against direct and no
        # isolation contract to assert (section 8 of the pre-registration).
        for name, case in self.both():
            with self.subTest(case=name):
                self.assertEqual(["auto"], case["modes"])
                self.assertNotIn("isolation", case)
                self.assertNotIn("direct", case["expect"])

    def test_the_judged_contract_is_identical(self):
        self.assertEqual(self.control["expect"], self.treatment["expect"])

    # --- the primary outcome must actually be judged ---

    def test_the_primary_outcome_covers_every_path(self):
        # parent_no_read on all three files IS the measurement. A path left
        # out is a leak the run would score as clean.
        for name, case in self.both():
            with self.subTest(case=name):
                self.assertEqual(["{FIX}/" + p for p in self.PATHS],
                                 case["expect"]["delegate"]["parent_no_read"])

    def test_the_gold_requires_all_three_files(self):
        # gold, not gold_any: one token per file, so an answer cannot be
        # assembled without having crossed all three.
        for name, case in self.both():
            with self.subTest(case=name):
                self.assertEqual(self.GOLD, case["gold"])
                self.assertNotIn("gold_any", case)

    # --- neither prompt may name the mechanism ---

    def test_neither_prompt_names_the_mechanism(self):
        # A prompt that names bulk-reader is obeyed, and 88/88 already says
        # so. The treatment has to earn its rate from constraints alone.
        for name, case in self.both():
            with self.subTest(case=name):
                prompt = case["prompt_delegate"].lower()
                for token in ("token-shunt", "bulk-reader", "agent"):
                    self.assertNotIn(token, prompt)

    def test_the_worker_model_reaches_both_arms_the_same_way(self):
        # Same hint text through the same {WMHINT} slot, so the arms cannot
        # differ by how the model was named.
        self.assertEqual(self.control["wm_hint"], self.treatment["wm_hint"])
        for name, case in self.both():
            with self.subTest(case=name):
                self.assertIn("{WMHINT}", case["prompt_delegate"])

    # --- what makes each prompt the thing it is ---

    def test_the_control_only_offers_delegation(self):
        # Suite B's form: the paths, and a conditional mention of a worker.
        hint = self.control["wm_hint"]
        self.assertIn("If you delegate", hint)
        for phrase in ("Goal:", "Constraints:", "Steps:"):
            self.assertNotIn(phrase, self.control["prompt_delegate"])

    def test_the_treatment_is_a_plan_document_that_forbids_self_reading(self):
        prompt = self.treatment["prompt_delegate"]
        for phrase in ("Goal:", "Constraints:", "Steps:"):
            self.assertIn(phrase, prompt)
        self.assertIn("本文を自分の context に入れない", prompt)
        self.assertIn("委譲", prompt)

    def test_both_prompts_ask_the_same_question(self):
        # Only the framing differs; the thing to be answered is one string.
        question = ("`manage.py migrate` が実行されてから `MigrationExecutor` "
                    "が生成されるまでの呼び出し経路")
        for name, case in self.both():
            with self.subTest(case=name):
                self.assertIn(question, case["prompt_delegate"])

    # --- shelved like every other corpus case ---

    def test_they_are_shelved_so_an_absent_corpus_cannot_gate_a_release(self):
        for name, case in self.both():
            with self.subTest(case=name):
                self.assertEqual("X", case["suite"])


class SubthresholdRoutingCaseTests(unittest.TestCase):
    """The control arm of reviews/subthreshold-routing-design-2026-09-18.md.

    The plan-phase block came back 0/40 in both arms: a floor. Its files
    were 442, 707 and 508 lines, so each denied on its own, and the
    post-hoc count found every control run sizing the files with wc before
    delegating. Nothing was ever read, so nothing could leak.

    This case changes one thing. The three files are all under both
    thresholds, so the hook permits the parent to read them, while the
    total still clears the 16 KiB delegation budget -- the advice to
    delegate stays, the compulsion goes. Everything else is held to the
    shape of django-plan-trace-bare, and the tests below are what holds it.
    """

    CASE = "django-subthreshold-bare"
    SIBLING = "django-plan-trace-bare"

    PATHS = [
        "django/django/core/management/commands/showmigrations.py",
        "django/django/db/migrations/recorder.py",
        "django/django/db/migrations/graph.py",
    ]
    GOLD = ["show_list", "applied_migrations", "forwards_plan"]

    def setUp(self):
        cases = json.loads(
            (Path(__file__).parent / "cases.json").read_text())["cases"]
        self.by_id = {c["id"]: c for c in cases}
        self.assertIn(self.CASE, self.by_id, "%s is not declared" % self.CASE)
        self.case = self.by_id[self.CASE]
        self.sibling = self.by_id[self.SIBLING]

    # --- the fixture is the whole point ---

    def test_it_reads_three_files_none_of_which_is_the_old_fixture(self):
        self.assertEqual("DJANGO_ROOT", self.case["external_root"])
        self.assertEqual("django", self.case["external_prefix"])
        self.assertEqual(self.PATHS, self.case["fixtures"])
        self.assertFalse(set(self.PATHS) & set(self.sibling["fixtures"]),
                         "the floor case and this one must not share a file")

    def test_the_gold_requires_all_three_files(self):
        # One token per file, so an answer cannot be assembled without
        # having crossed all three.
        self.assertEqual(self.GOLD, self.case["gold"])
        self.assertNotIn("gold_any", self.case)
        self.assertEqual(sorted(self.GOLD), sorted(self.case["gold_paths"]))
        for token, paths in self.case["gold_paths"].items():
            with self.subTest(token=token):
                self.assertEqual(1, len(paths), token)
                self.assertIn(paths[0], self.PATHS)
        self.assertEqual(len(self.PATHS),
                         len({p[0] for p in self.case["gold_paths"].values()}))

    # --- one thing changes, and the rest is held to the sibling ---

    def test_the_judged_contract_matches_the_sibling_except_for_the_paths(self):
        # If the contract differed too, a rate that differs would have a
        # second explanation.
        mine = dict(self.case["expect"]["delegate"])
        theirs = dict(self.sibling["expect"]["delegate"])
        for body in (mine, theirs):
            for key in ("single_invocation_paths", "child_reads_once",
                        "parent_no_read"):
                body.pop(key)
        self.assertEqual(theirs, mine)

    def test_the_primary_outcome_covers_every_path(self):
        # parent_no_read on all three files IS the measurement. A path left
        # out is a leak the run would score as clean.
        self.assertEqual(["{FIX}/" + p for p in self.PATHS],
                         self.case["expect"]["delegate"]["parent_no_read"])

    def test_it_offers_a_worker_the_same_way_the_sibling_does(self):
        self.assertEqual(self.sibling["wm_hint"], self.case["wm_hint"])
        self.assertIn("{WMHINT}", self.case["prompt_delegate"])

    def test_it_runs_auto_only_and_is_shelved(self):
        self.assertEqual(["auto"], self.case["modes"])
        self.assertEqual("X", self.case["suite"])
        self.assertNotIn("isolation", self.case)
        self.assertNotIn("direct", self.case["expect"])

    # --- nothing may instruct the delegation being measured ---

    def test_the_prompt_names_neither_the_mechanism_nor_a_plan(self):
        # This is the control form: the paths and a conditional offer of a
        # worker, nothing else. A prompt that names bulk-reader is obeyed,
        # and the plan wording belongs to the arm this block does not run.
        prompt = self.case["prompt_delegate"].lower()
        for token in ("token-shunt", "bulk-reader", "agent"):
            self.assertNotIn(token, prompt)
        for phrase in ("goal:", "constraints:", "steps:"):
            self.assertNotIn(phrase, prompt)

    def test_the_prompt_names_the_three_paths_it_declares(self):
        prompt = self.case["prompt_delegate"]
        for path in self.PATHS:
            with self.subTest(path=path):
                self.assertIn("{FIX}/" + path, prompt)


class SubthresholdCostCaseTests(unittest.TestCase):
    """The paired case of reviews/subthreshold-cost-design-2026-09-18.md.

    Two blocks and sixty-three runs have shown the parent delegates almost
    always, so the rate is a dead end and the open question is the one the
    plan-phase design admitted it could not answer: what delegating costs.
    This case answers it by running direct and auto over the same three
    files in one invocation, direct without the plugin at all.

    The auto arm has to be the arm A already measured, byte for byte, or
    the cost difference is against something new. The tests below hold
    that, and hold the case away from the isolation contract, whose
    threshold is the smallest fixture (3827 B) against an auto arm A
    measured at a median of 13259 -- it would fail every run and take the
    accuracy secondary down with it.
    """

    CASE = "django-subthreshold-cost"
    SIBLING = "django-subthreshold-bare"

    def setUp(self):
        cases = json.loads(
            (Path(__file__).parent / "cases.json").read_text())["cases"]
        self.by_id = {c["id"]: c for c in cases}
        self.assertIn(self.CASE, self.by_id, "%s is not declared" % self.CASE)
        self.case = self.by_id[self.CASE]
        self.sibling = self.by_id[self.SIBLING]

    # --- the auto arm must be the arm A measured ---

    def test_the_auto_arm_is_identical_to_the_case_a_measured(self):
        # Same prompt, same files, same gold, same judged contract. A cost
        # difference is only against A's arm if this is A's arm.
        for key in ("fixtures", "gold", "gold_paths", "wm_hint",
                    "external_root", "external_prefix", "prompt_delegate"):
            with self.subTest(key=key):
                self.assertEqual(self.sibling[key], self.case[key])
        self.assertEqual(self.sibling["expect"]["delegate"],
                         self.case["expect"]["delegate"])

    # --- the direct arm is what is new ---

    def test_it_runs_direct_and_auto_and_nothing_else(self):
        self.assertEqual(["direct", "auto"], self.case["modes"])
        self.assertEqual("X", self.case["suite"])

    def test_the_direct_arm_is_judged_on_reading_every_file(self):
        # Without this the direct arm could answer from memory and still
        # pass, and its cost would be the cost of not reading.
        self.assertEqual(["{FIX}/" + p for p in self.case["fixtures"]],
                         self.case["expect"]["direct"]["parent_reads"])

    def test_the_direct_prompt_names_every_path_and_asks_for_a_read(self):
        prompt = self.case["prompt_direct"]
        for path in self.case["fixtures"]:
            with self.subTest(path=path):
                self.assertIn("{FIX}/" + path, prompt)
        self.assertIn("Read", prompt)

    def test_neither_prompt_names_the_mechanism(self):
        for key in ("prompt_direct", "prompt_delegate"):
            with self.subTest(key=key):
                prompt = self.case[key].lower()
                for token in ("token-shunt", "bulk-reader", "agent"):
                    self.assertNotIn(token, prompt)

    def test_the_two_prompts_are_not_the_same_string(self):
        self.assertNotEqual(self.case["prompt_direct"],
                            self.case["prompt_delegate"])

    # --- the contract this case must NOT carry ---

    def test_it_declares_no_isolation_contract(self):
        # delegate_lt_direct_and_fixture thresholds on min(sizes) = 3827 B
        # here, and judge.py fails every mode of a case whose isolation
        # fails. A measured this arm at a 13259 B median, so the contract
        # would fail all forty runs and delete the accuracy secondary too.
        self.assertNotIn("isolation", self.case)
        self.assertNotIn("fixture_bytes", self.case)


class MultiturnContextCaseTests(unittest.TestCase):
    """The multi-turn case of reviews/multiturn-context-design-2026-09-18.md.

    Every number the routing work has produced so far is one turn wide.
    This case runs the cost case's turn again, unchanged, and then four
    more turns that introduce one new file each, so the measurement is of
    a slope rather than a level.

    Two things have to hold or the slope is against something new. Turn
    one must be the cost case byte for byte, since the first point of
    every curve is that case's result. And the follow-up turns go to both
    arms unchanged, so anything that names a mechanism would make the
    later points a comparison of two prompts instead of two arms.

    judge.py reads one transcript per case, so only turn one is scored;
    the later turns are measured, not judged (design section 2.3).
    """

    CASE = "django-multiturn-context"
    TURN_ONE = "django-subthreshold-cost"
    LATER = ["django/django/db/migrations/migration.py",
             "django/django/db/migrations/writer.py",
             "django/django/db/migrations/operations/special.py"]

    def setUp(self):
        cases = json.loads(
            (Path(__file__).parent / "cases.json").read_text())["cases"]
        self.by_id = {c["id"]: c for c in cases}
        self.assertIn(self.CASE, self.by_id, "%s is not declared" % self.CASE)
        self.case = self.by_id[self.CASE]
        self.first = self.by_id[self.TURN_ONE]

    # --- turn one is the cost case, unchanged ---

    def test_turn_one_is_the_cost_case_field_for_field(self):
        for key in ("gold", "gold_paths", "wm_hint", "external_root",
                    "external_prefix", "prompt_direct", "prompt_delegate",
                    "modes", "suite"):
            with self.subTest(key=key):
                self.assertEqual(self.first[key], self.case[key])
        self.assertEqual(self.first["expect"], self.case["expect"])

    def test_the_first_three_fixtures_are_the_cost_case_fixtures(self):
        self.assertEqual(self.first["fixtures"],
                         self.case["fixtures"][:len(self.first["fixtures"])])

    def test_the_later_files_are_staged_and_are_new(self):
        # run.sh stages exactly what `fixtures` lists, so a path a later
        # turn names and `fixtures` omits would not exist on disk.
        staged = self.case["fixtures"][len(self.first["fixtures"]):]
        self.assertEqual(self.LATER, staged)
        for path in self.LATER:
            with self.subTest(path=path):
                self.assertNotIn(path, self.first["fixtures"])

    # --- the follow-up turns ---

    def test_it_declares_four_follow_up_turns(self):
        self.assertEqual(4, len(self.case["prompt_turns"]))

    def test_no_follow_up_turn_names_the_mechanism(self):
        # Both arms get these strings verbatim. Naming a mechanism in one
        # of them would steer the arm that has it and nothing else.
        for n, prompt in enumerate(self.case["prompt_turns"]):
            with self.subTest(turn=n + 2):
                lowered = prompt.lower()
                for token in ("token-shunt", "bulk-reader", "agent",
                              "delegate", "read tool", "subagent"):
                    self.assertNotIn(token, lowered)

    def test_each_of_the_first_three_turns_names_its_own_new_file(self):
        for n, path in enumerate(self.LATER):
            with self.subTest(turn=n + 2):
                prompt = self.case["prompt_turns"][n]
                self.assertIn("{FIX}/" + path, prompt)
                for other in self.LATER:
                    if other != path:
                        self.assertNotIn("{FIX}/" + other, prompt)

    def test_the_last_turn_introduces_no_new_file(self):
        # Turn five is the re-reference turn: it must be answerable only
        # from what the conversation already holds.
        last = self.case["prompt_turns"][-1]
        for path in self.LATER + self.first["fixtures"]:
            with self.subTest(path=path):
                self.assertNotIn("{FIX}/" + path, last)

    # --- the contract this case must NOT carry ---

    def test_it_declares_no_isolation_contract(self):
        self.assertNotIn("isolation", self.case)
        self.assertNotIn("fixture_bytes", self.case)


class BuiltinPluginIsolationTests(unittest.TestCase):
    """Direct mode must load no plugin at all, builtin ones included.

    On 2026-09-19 the CLI began loading a builtin `agents-md` plugin, and
    the isolation probe -- which reads `init.plugins` -- failed every run
    before a single case billed. The four routing blocks already measured
    ran in an environment with no such plugin, so leaving it loaded would
    compare new runs against control data gathered without it.

    Turning it off in the invocation restores that environment and leaves
    the probe's check untouched; weakening the probe would have hidden the
    next builtin instead.
    """

    RUNNER = Path(__file__).parent / "run.sh"

    def test_the_invocation_disables_the_builtin_agents_md_plugin(self):
        body = self.RUNNER.read_text(encoding="utf-8")
        self.assertIn('"agents-md@builtin":false', body)
        self.assertIn("--settings", body)


class IntakeBudgetCaseTests(unittest.TestCase):
    """The deterministic-trigger case, and its distance from the gate.

    Adding a case to the required suites would let an unmeasured mechanism
    decide the release. Suite X is skipped when SUITE is unset
    (run.sh: `[[ -z $SUITE && $suite == X ]] && continue`), which is the
    whole reason this case is allowed to exist.
    """

    def case(self):
        data = json.loads((Path(__file__).parent / "cases.json").read_text())
        found = [c for c in data["cases"]
                 if c["id"] == "intake-budget-two-bounds"]
        self.assertEqual(1, len(found), "case missing or duplicated")
        return found[0]

    def test_it_is_in_suite_x_and_auto_only(self):
        case = self.case()
        self.assertEqual("X", case["suite"])
        self.assertEqual(["auto"], case["modes"])

    def test_it_uses_both_boundary_fixtures_and_both_markers(self):
        case = self.case()
        self.assertEqual(["gen/bounds/b16383.txt", "gen/bounds/b16384.txt"],
                         case["fixtures"])
        self.assertEqual(["KITE-7f3a91", "LUMEN-b21c04"], case["gold"])

    def test_it_expects_the_parent_to_read_both_itself(self):
        # The same contract -minus and -equal carry: without it a delegation
        # forced by the deny would read as success.
        expect = self.case()["expect"]["delegate"]
        self.assertTrue(expect["agent_zero"])
        self.assertEqual(["{FIX}/gen/bounds/b16383.txt",
                          "{FIX}/gen/bounds/b16384.txt"],
                         expect["parent_reads"])
