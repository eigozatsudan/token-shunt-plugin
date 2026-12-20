"""Exercise the commands Codex discovers in the actual distribution, without a model."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
ZIP = ROOT / 'token-shunt-codex.zip'


class CodexTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bundle = tempfile.TemporaryDirectory(prefix='codex market ')
        cls.market = Path(cls.bundle.name)
        with zipfile.ZipFile(ZIP) as z:
            for item in z.infolist():
                Path(z.extract(item, cls.market)).chmod(item.external_attr >> 16 & 0o777)
        cls.plugin = cls.market / 'plugins/token-shunt'
        cls.registry = json.loads((cls.plugin / 'hooks/hooks.json').read_bytes())['hooks']

    @classmethod
    def tearDownClass(cls):
        cls.bundle.cleanup()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.env = dict(PATH=os.environ['PATH'], HOME=tmp.name, TMPDIR=tmp.name,
                        PLUGIN_ROOT=str(self.plugin), PYTHONDONTWRITEBYTECODE='1')
        self.big = self.root / 'large file.ts'
        self.big.write_text('line\n' * 605)
        self.small = self.root / 'small.ts'
        self.small.write_text('hello\n')
        self.prompt = 'TOKEN_SHUNT_READER\nQuestion about %s\npaths:\n%s (3025 B)' % (
            self.small, self.big)

    def hook(self, event, tool=None, inp=None, **kwargs):
        data = dict(session_id='s', turn_id='parent', cwd=str(self.root), hook_event_name=event)
        if tool:
            data.update(tool_name=tool, tool_use_id='use', tool_input=inp)
        data.update(kwargs)
        groups = [g for g in self.registry[event] if re.fullmatch(g.get('matcher', '.*'), tool or '')]
        self.assertEqual(len(groups), 1)
        cmd, = groups[0]['hooks']
        proc = subprocess.run(['bash', '-c', cmd['command']], env=self.env, cwd=self.market,
                              input=json.dumps(data), capture_output=True, text=True, timeout=12)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout or '{}')

    def bash(self, command, **kw):
        return self.hook('PreToolUse', 'Bash', {'command': command}, **kw)

    def denied(self, out):
        self.assertEqual(out['hookSpecificOutput']['permissionDecision'], 'deny')
        return out['hookSpecificOutput']['permissionDecisionReason']

    def spawn(self, role='explorer', message=None, **kw):
        return self.hook('PreToolUse', 'spawn_agent',
                         dict(message=message or self.prompt, agent_type=role, **kw))

    def launched(self, reply, **kw):
        return self.hook('PostToolUse', 'spawn_agent',
                         dict(message=self.prompt, agent_type='explorer'), tool_response=reply, **kw)

    def stop(self, text, **kwargs):
        return self.hook('SubagentStop', agent_id='child', turn_id='other',
                         last_assistant_message=text, **kwargs)

    def test_archive_matches_sources(self):
        subprocess.run([sys.executable, str(ROOT/'scripts/build-codex.py'), '--check'], check=True)
        entry, = json.loads((self.market/'.agents/plugins/marketplace.json').read_bytes())['plugins']
        self.assertEqual(self.market / entry['source']['path'], self.plugin)
        cfg = json.loads((self.plugin/'.codex-plugin/plugin.json').read_bytes())
        self.assertEqual(cfg['name'], entry['name'])
        self.assertEqual(self.plugin / cfg['hooks'], self.plugin / 'hooks/hooks.json')
        for name in ['bulk-reader', 'code-writer']:
            text = (self.plugin/cfg['skills']/name/'SKILL.md').read_text()
            self.assertIn('name: ' + name, text)
            self.assertNotRegex(text, 'haiku|sonnet|Claude Code')
        for name in ('token_shunt_reader', 'token_shunt_writer'):
            agent = (self.market/'agents'/(name+'.toml')).read_text()
            if sys.version_info >= (3, 11):
                import tomllib
                profile = tomllib.loads(agent)
                self.assertEqual(profile['name'], name)
                self.assertTrue(profile['developer_instructions'])
        self.assertEqual(self.hook('SessionStart'), {})

    def test_codex_bash_guidance_and_cwd(self):
        self.assertEqual(self.bash('cat small.ts'), {})
        msg = self.denied(self.bash("cat 'large file.ts'"))
        self.assertIn('token-shunt:bulk-reader', msg)
        self.assertIn(str(self.big), msg)
        guidance = msg.partition('\npaths:\n')[0]
        self.assertNotRegex(guidance, 'haiku|sonnet|/token-shunt:|subagent_type|targeted Read')
        self.denied(self.bash("cat 'large file.ts'", agent_type='token-shunt:bulk-reader'))
        self.assertEqual(self.bash("rg -n -m 3 line 'large file.ts'"), {})
        self.denied(self.bash("rg -n line 'large file.ts'"))
        self.assertEqual(self.bash('npm run build'), {})
        self.denied(self.hook('PreToolUse', 'Bash', {}))

    def test_sed_allows_only_simple_bounded_ranges(self):
        for args in ["'1,20p'", '1,350p', '"401,605p"', '605p']:
            self.assertEqual(self.bash("sed -n %s -- 'large file.ts'" % args), {})
        for cmd in ["sed -n '1,351p' 'large file.ts'", "sed -n '1,20p;p' 'large file.ts'",
                    "sed -n '1,20p' 'large file.ts'; cat 'large file.ts'",
                    "sed -n '10,9p' 'large file.ts'"]:
            self.denied(self.bash(cmd))
        self.big.write_bytes(b'a' * 70000)
        self.denied(self.bash("sed -n '1p' 'large file.ts'"))

    def test_separate_sed_ranges_are_guided_without_relaxing_the_gate(self):
        for path in (self.plugin/'skills/bulk-reader/SKILL.md',
                     self.market/'agents/token_shunt_reader.toml'):
            self.assertIn('one range per sed command', path.read_text())
        reason = self.denied(self.bash("sed -n '4,14p;479,501p' -- 'large file.ts'"))
        self.assertIn('one range per sed command', reason)
        self.assertIn(str(self.big), reason.partition('\npaths:\n')[2])
        for span in ('4,14p', '479,501p'):
            self.assertEqual(self.bash("sed -n '%s' -- 'large file.ts'" % span), {})

    def test_budget_pairs_calls_and_respects_session(self):
        self.env['TOKEN_SHUNT_SESSION_BUDGET_BYTES'] = '5'
        self.assertEqual(self.bash('cat small.ts'), {})
        inp = {'command': 'cat small.ts'}
        self.hook('PostToolUse', 'Bash', inp, tool_use_id='other', tool_response='not a read')
        self.assertEqual(self.bash('cat small.ts'), {})
        self.hook('PostToolUse', 'Bash', inp, tool_response='hello\n')
        self.assertIn('budget', self.denied(self.bash('cat small.ts')))
        self.assertEqual(self.bash('cat small.ts', session_id='next'), {})
        self.assertEqual(self.bash("sed -n '1p' small.ts"), {})

    def test_spawn_is_scoped_to_our_workers(self):
        self.assertEqual(self.spawn(message='unrelated', model='auto'), {})
        self.assertEqual(self.spawn(role='token_shunt_reader'), {})
        self.assertEqual(self.spawn(), {})
        self.denied(self.spawn(model='haiku'))
        self.denied(self.spawn(message='TOKEN_SHUNT_READER\npaths:\nrelative.ts'))
        self.denied(self.spawn(message=self.prompt + '\n' + str(self.big)))
        writer = 'TOKEN_SHUNT_WRITER\nReference: %s\nTarget: %s'
        self.assertEqual(self.spawn('worker', writer % (self.big, self.root/'new.ts')), {})
        self.denied(self.spawn('token_shunt_writer', writer % (self.big, self.big)))

    def test_lock_only_after_confirmed_launch(self):
        self.prompt = 'TOKEN_SHUNT_READER\npaths:\n' + str(self.small)
        self.assertEqual(self.launched({'error': 'not started'}), {})
        self.assertEqual(self.bash('cat small.ts'), {})
        self.launched({'agent_id': 'child'})
        self.assertIn('worker', self.denied(self.bash('cat small.ts')))
        self.assertEqual(self.bash('cat small.ts', session_id='next'), {})

    def test_worker_and_parent_repair_once_without_saving_text(self):
        self.launched(json.dumps({'agent_id': 'child'}))
        self.assertEqual(self.stop('plain prose')['decision'], 'block')
        self.assertEqual(self.stop('plain prose', stop_hook_active=True), {})
        self.assertEqual(self.stop('confirmed: %s — outside' % self.small)['decision'], 'block')
        fact = 'confirmed: %s — distinctive fact' % self.big
        self.assertEqual(self.stop(fact), {})
        self.assertEqual(self.hook('Stop', last_assistant_message='lost')['decision'], 'block')
        self.assertEqual(self.hook('Stop', last_assistant_message=fact), {})
        self.assertEqual(self.hook('Stop', last_assistant_message='lost', turn_id='other'), {})
        self.assertEqual(self.hook('Stop', last_assistant_message='lost', session_id='other'), {})
        self.assertEqual(self.hook('Stop', last_assistant_message='lost', stop_hook_active=True), {})
        for path in self.root.rglob('*.json'):
            self.assertNotIn('distinctive fact', path.read_text())

    def test_worker_exemptions_and_switch(self):
        self.assertEqual(self.stop('ok', agent_type='explorer'), {})
        self.assertEqual(self.stop('ok', agent_type='token_shunt_writer'), {})
        self.assertEqual(self.stop('ok', agent_type='token_shunt_reader')['decision'], 'block')
        self.assertEqual(self.stop('unconfirmed: not readable', agent_type='token_shunt_reader'), {})
        self.env['TOKEN_SHUNT_SENDBACK'] = 'off'
        self.assertEqual(self.stop('ok', agent_type='token_shunt_reader'), {})
        self.denied(self.bash("cat 'large file.ts'"))

    def test_task_name_launch_matches_the_child_header_and_parent_turn(self):
        log = self.root / 'trial.jsonl'
        self.env['SENDBACK_TRIAL_LOG'] = str(log)
        self.launched('{"task_name":"/root/radius"}')
        transcript = self.root / 'child.jsonl'
        meta = dict(id='child', parent_thread_id='s', agent_path='/root/radius')
        transcript.write_text(json.dumps(dict(type='session_meta', payload=meta)) + '\ninvalid tail')
        fact = 'confirmed: %s — radius verified' % self.big
        self.assertEqual(self.stop(fact, agent_transcript_path=str(transcript)), {})
        self.assertEqual(self.hook('Stop', last_assistant_message='lost')['decision'], 'block')
        self.assertEqual(self.hook('Stop', last_assistant_message=fact), {})
        self.assertEqual(self.hook('Stop', last_assistant_message='lost', turn_id='new'), {})
        rows = [json.loads(line) for line in log.read_text().splitlines()]
        self.assertTrue(rows[0]['launch_matched'])
        self.assertEqual([r['lost_lines'] for r in rows[1:]], [1, 0])
        self.assertNotIn('radius verified', log.read_text())

    def test_v2_namespaced_launch_checks_paths_and_enforces_retention(self):
        # CLI 0.179.0 sends the concatenated name to both hooks, but the
        # transcript records namespace and name in separate fields.
        tool = 'collaborationspawn_agent'
        inp = dict(agent_type='token_shunt_reader', task_name='radius', message=self.prompt)
        bad = dict(inp, message='TOKEN_SHUNT_READER\npaths:\nrelative.ts')
        self.denied(self.hook('PreToolUse', tool, bad))
        unrelated = dict(bad, agent_type='explorer', message='unrelated')
        self.assertEqual(self.hook('PreToolUse', tool, unrelated), {})
        self.assertEqual(self.hook('PreToolUse', tool, inp), {})
        self.hook('PostToolUse', tool, inp, tool_response='{"task_name":"/root/radius"}')
        self.assertIn('worker', self.denied(self.bash("cat 'large file.ts'")))
        log = self.root/'trial.jsonl'
        self.env['SENDBACK_TRIAL_LOG'] = str(log)
        transcript = self.root/'reader.jsonl'
        meta = dict(id='child', parent_thread_id='s', agent_path='/root/radius')
        transcript.write_text(json.dumps(dict(type='session_meta', payload=meta)) + '\n')
        first = 'confirmed: %s — settings' % self.big
        both = first + '\nconfirmed: %s — usage' % self.big
        self.assertEqual(self.stop(both, agent_type='token_shunt_reader',
                                   agent_transcript_path=str(transcript)), {})
        self.assertEqual(self.hook('Stop', last_assistant_message=first)['decision'], 'block')
        self.assertEqual(self.hook('Stop', last_assistant_message=both), {})
        worker, missing, restored = map(json.loads, log.read_text().splitlines())
        self.assertTrue(worker['launch_matched'])
        self.assertEqual((missing['expected_lines'], missing['lost_lines']), (2, 1))
        self.assertEqual(restored['lost_lines'], 0)

    def declare(self, files, marker='READER', **kw):
        command = "wc -lc -- %s # TOKEN_SHUNT_%s" % (
            ' '.join("'%s'" % f for f in files), marker)
        self.assertEqual(self.bash(command), {})
        self.hook('PostToolUse', 'Bash', {'command': command}, **kw)

    def test_opaque_declaration_is_scoped_and_consumed_once(self):
        tool = 'collaborationspawn_agent'
        inp = dict(agent_type='token_shunt_reader', message='gAAAA' + 'A' * 100)
        self.denied(self.hook('PreToolUse', tool, inp))
        self.declare([self.big], tool_response={'exit_code': 1})
        self.denied(self.hook('PreToolUse', tool, inp, tool_use_id='failed'))
        self.declare([self.big])
        for mismatch in (dict(turn_id='other'), dict(session_id='other')):
            self.denied(self.hook('PreToolUse', tool, inp, **mismatch))
        self.denied(self.hook('PreToolUse', tool, dict(inp, message='missing paths')))
        self.assertEqual(self.hook('PreToolUse', tool, inp), {})
        self.denied(self.hook('PreToolUse', tool, inp, tool_use_id='next'))
        self.assertEqual(self.hook('PostToolUse', tool, inp, tool_use_id='wrong',
                                   tool_response={'agent_id': 'other'}), {})
        self.hook('PostToolUse', tool, inp, tool_response={'agent_id': 'child'})
        self.assertEqual(self.stop('confirmed: %s — outside' % self.small)['decision'], 'block')
        self.assertEqual(self.stop('confirmed: %s — inside' % self.big), {})
        self.assertEqual(self.hook('Stop', last_assistant_message='lost')['decision'], 'block')
        self.denied(self.hook('PreToolUse', tool, inp))

    def test_opaque_writer_and_explorer_do_not_mix_roles(self):
        tool = 'collaborationspawn_agent'
        inp = dict(agent_type='explorer', task_name='token_shunt_reader',
                   message='gAAAA' + 'A' * 100)
        self.assertEqual(self.hook('PreToolUse', tool, dict(inp, task_name='other')), {})
        writer = dict(inp, agent_type='token_shunt_writer')
        self.declare([self.small], 'WRITER ' + str(self.root/'new file.ts'))
        self.denied(self.hook('PreToolUse', tool, inp))
        self.assertEqual(self.hook('PreToolUse', tool, writer, tool_use_id='writer'), {})
        self.declare([self.small, self.big])
        self.assertEqual(self.hook('PreToolUse', tool, inp), {})
        self.hook('PostToolUse', tool, inp, tool_response={'agent_id': 'child'})
        self.assertIn('worker', self.denied(self.bash('cat small.ts')))
        self.assertIn('worker', self.denied(self.bash("cat 'large file.ts'")))
        note = self.hook('PostToolUse', tool, writer, tool_use_id='writer',
                         tool_response={'agent_id': 'writer'})
        self.assertIn('Verify', note['hookSpecificOutput']['additionalContext'])

    def test_unrelated_or_incomplete_transcripts_never_attribute_a_report(self):
        self.launched({'task_name': '/root/radius'})
        transcript = self.root / 'child.jsonl'
        meta = dict(id='child', parent_thread_id='s', agent_path='/root/radius')
        for payload in (dict(meta, id='other'), dict(meta, parent_thread_id='other'),
                        dict(meta, agent_path='/root/different'), {}, None):
            transcript.write_text(json.dumps(dict(type='session_meta', payload=payload)))
            fact = 'confirmed: %s — unrelated' % self.big
            self.assertEqual(self.stop(fact, agent_transcript_path=str(transcript)), {})
            self.assertEqual(self.hook('Stop', last_assistant_message='lost'), {})
        transcript.write_text('{')
        self.assertEqual(self.stop('ok', agent_type='token_shunt_reader',
                                   agent_transcript_path=str(transcript))['decision'], 'block')


if __name__ == '__main__':
    unittest.main()
