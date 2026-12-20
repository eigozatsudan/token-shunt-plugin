"""Codex event adapter. All hook dependencies live beside this file in the ZIP."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import delegated_paths
import hook_event
import intake_ledger
import reader_scope
import sendback_retention as retention
import sendback_stop
import session_state
from hook_log import append_record


HERE = Path(__file__).resolve().parent
READER = 'token_shunt_reader'
WRITER = 'token_shunt_writer'
# Recognize one literal file and one print command. Anything with shell
# expansion, more sed operations or a pipeline stays in the Bash parser.
FILE = r"(?:'([^'\r\n]+)'|([a-zA-Z0-9_./+-]+))"
SED = re.compile(r"""sed[ \t]+-n[ \t]+(['"]?)([1-9]\d{0,8})(?:,([1-9]\d{0,8}))?p\1"""
                 r"[ \t]+(?:--[ \t]+)?" + FILE, re.ASCII)
CAT = re.compile(r"cat[ \t]+(?:--[ \t]+)?" + FILE)


def deny(reason):
    return {'hookSpecificOutput': {'hookEventName': 'PreToolUse',
            'permissionDecision': 'deny', 'permissionDecisionReason': 'token-shunt: ' + reason}}


def contextual(message):
    return {'hookSpecificOutput': {'hookEventName': 'PostToolUse',
                                   'additionalContext': 'token-shunt: ' + message}}


def bash_pre(event):
    command = event['tool_input'].get('command')
    if not isinstance(command, str):
        return deny('Bash input requires a command string.')
    # Codex does not guarantee a role on shell events. A worker uses the
    # same bounded ranges as its parent, never a blanket Bash exemption.
    payload = dict(event, agent_type=None)
    name = 'check-bash-read'
    match = SED.fullmatch(command.strip(' \t'))
    if match:
        _, first, last, quoted, literal = match.groups()
        path, offset, end = quoted or literal, int(first), int(last or first)
        cwd = event.get('cwd', os.getcwd())
        if (not isinstance(cwd, str) or not os.path.isabs(cwd) or
                path.startswith('-') or end < offset or '\0' in path):
            return deny('Use an absolute file path and ascending sed line numbers.')
        if not os.path.isfile(os.path.join(cwd, path)):
            return deny('Use a regular file for a line-range read.')
        # The native Read gate exempts images and notebooks. sed emits
        # their raw bytes, so leave these operands with the Bash gate.
        if not path.lower().endswith(intake_ledger.BINARY):
            name = 'check-file-size'
            # The internal range scan is not a separate Claude read event.
            payload.pop('hook_event_name', None)
            payload.update(tool_name='Read', tool_input={
                'file_path': path, 'offset': offset, 'limit': end - offset + 1})
    cat = CAT.fullmatch(command.strip(' \t'))
    if cat and not event.get('agent_id'):
        reason = delegated_paths.deny_reason(dict(payload, tool_name='Read',
                 tool_input={'file_path': cat[1] or cat[2]}))
        if reason:
            return deny(reason)
    result = subprocess.run([str(HERE / name)], input=json.dumps(payload).encode(),
                            stdout=subprocess.PIPE, timeout=8, check=True)
    if not result.stdout.strip():
        if name == 'check-file-size':
            intake_ledger.mark_reader(payload)
        return {}
    out = json.loads(result.stdout)
    decision = out['hookSpecificOutput']
    reason = decision['permissionDecisionReason']
    # Keep literal paths (even ones containing punctuation) untouched.
    head, sep, paths = reason.partition('\npaths:\n')
    head = head.replace('/token-shunt:bulk-reader', 'the token-shunt:bulk-reader skill')
    head = head.replace('targeted Read of the original', 'bounded sed -n line range')
    if name == 'check-bash-read' and re.match(r'^sed[ \t]+-n[ \t]', command.lstrip()):
        # The Bash fallback measures the file, not the selected output.
        head = ("Use one range per sed command, e.g. sed -n '10,20p' -- '/absolute/path'. "
                'Read separate ranges in separate calls. The file check reported: ' + head)
    decision['permissionDecisionReason'] = head + sep + paths
    return out


# In v2, some model-generated launch messages are opaque to hooks. A
# marked, literal size check can declare the same paths independently.
# Do not collect ordinary shell history or attempt to decode messages.
DECLARATION = re.compile(
    r"wc[ \t]+-lc[ \t]+--(?P<files>(?:[ \t]+" + FILE + r"){1,3})"
    r"[ \t]+# TOKEN_SHUNT_(?P<role>READER|WRITER)(?:[ \t]+(?P<target>/[^\r\n]+))?")
OPAQUE = re.compile(r'gAAAA[A-Za-z0-9_-]{90,}={0,2}')


def declaration_path(event):
    path = state_path(event)
    return path.with_suffix('.declaration.json') if path else None


def declare(event, match):
    import shlex
    turn = event.get('turn_id')
    if not turn:
        return
    files = shlex.split(match['files'])
    target = match['target']
    role = READER if match['role'] == 'READER' else WRITER
    message = ''
    response = event.get('tool_response')
    failed = isinstance(response, dict) and response.get('exit_code', 0) != 0
    if not failed and all(os.path.isabs(f) and os.path.isfile(f) for f in files):
        if role == READER and not target:
            message = 'paths:\n' + '\n'.join(files)
        elif role == WRITER and len(files) == 1 and target:
            message = 'Reference: %s\nTarget: %s' % (files[0], target)

    def save(state):
        if not isinstance(state, dict) or state.get('turn') != turn:
            state = {'turn': turn, 'calls': {}}
        state['pending'] = {'role': role, 'message': message}
        return state

    session_state.update_json(declaration_path(event), save)


def declared_message(event, role, pre):
    # Reserve one declaration per tool call so interleaved PostToolUse
    # events cannot take each other's scope.
    turn, call = event.get('turn_id'), event.get('tool_use_id')
    if not turn or not isinstance(call, str) or not call:
        return None
    message = None

    def take(state):
        nonlocal message
        if not isinstance(state, dict) or state.get('turn') != turn:
            return None
        calls = state['calls']
        entry = state.get('pending') if pre else calls.get(call)
        if not entry or entry['role'] != role:
            return None
        if pre:
            if call in calls:
                return None
            calls[call] = state.pop('pending')
            state['calls'] = dict(list(calls.items())[-32:])
        else:
            del calls[call]
        message = entry['message']
        return state

    if session_state.update_json(declaration_path(event), take):
        return message
    return None


def bash_post(event):
    command = event['tool_input'].get('command')
    match = DECLARATION.fullmatch(command.strip(' \t')) if isinstance(command, str) else None
    if match:
        declare(event, match)
    if not intake_ledger.budget():
        return {}
    response = event.get('tool_response')
    if isinstance(response, str):
        response = {'stdout': response}
    if isinstance(response, dict):
        text = response.get('stdout', response.get('output'))
        if isinstance(text, str) and response.get('exit_code', 0) == 0:
            intake_ledger.charge(dict(event, tool_response=dict(response, stdout=text)))
    return {}


def role_of(inp):
    role = inp.get('agent_type')
    if role in (READER, WRITER):
        return role
    msg = inp.get('message')
    if isinstance(msg, str) and role in (None, 'default', 'explorer', 'worker'):
        return {'TOKEN_SHUNT_READER': READER, 'TOKEN_SHUNT_WRITER': WRITER}.get(
            msg.partition('\n')[0].strip())
    return None


def launch_check(inp, role):
    if inp.get('model') in ('haiku', 'sonnet', 'auto'):
        return deny('Omit model to inherit the Codex configuration.')
    message = inp.get('message')
    if not isinstance(message, str):
        return deny('Provide a worker message with explicit absolute paths.')
    if role == READER:
        blocks = list(re.finditer(r'(?im)^[ \t]*paths:[ \t]*\r?$', message))
        rows = message[blocks[-1].end():].strip().splitlines() if blocks else []
        if not 1 <= len(rows) <= 3 or len(reader_scope.paths_in(message)) != len(rows):
            return deny('End with paths: and one to three distinct existing absolute file paths.')
    else:
        ref = reader_scope.writer_paths(message, 'reference')
        target = reader_scope.writer_paths(message, 'target')
        if (len(ref) != 1 or len(target) != 1 or ref == target or
                not os.path.isfile(next(iter(ref))) or os.path.isdir(next(iter(target)))):
            return deny('Give one existing absolute Reference: and one distinct absolute Target: file.')
    return {}


def state_path(event):
    sid = event.get('session_id')
    if not isinstance(sid, str) or not sid:
        return None
    value = sendback_stop.relapse_state_path('codex\0' + sid)
    return Path(value) if value else None


def workers(state):
    if not isinstance(state, dict):
        return {}
    return {k: v for k, v in state.items() if isinstance(v, dict)}


def task_key(name):
    # Codex multi-agent v2 returns a canonical task path in place of an ID.
    # Use a separate key space so a task name cannot shadow a thread ID.
    if isinstance(name, str) and name.startswith('/') and len(name) > 1:
        return 'task\0' + name
    return None


def worker_key(event, known):
    agent = event.get('agent_id')
    if not isinstance(agent, str) or not agent:
        return None
    if agent in known:
        return agent
    path = event.get('agent_transcript_path')
    if not (known and isinstance(path, str) and os.path.isabs(path) and os.path.isfile(path)):
        return None
    # SubagentStop supplies the thread ID, not the task path. Read only
    # the bounded session metadata header. Never guess by role or order.
    try:
        with open(path, 'rb') as source:
            row = json.loads(source.readline(262144))
    except (OSError, ValueError):
        return None
    if not isinstance(row, dict) or row.get('type') != 'session_meta':
        return None
    meta = row.get('payload')
    if (not isinstance(meta, dict) or meta.get('id') != agent or
            meta.get('parent_thread_id') != event.get('session_id')):
        return None
    return task_key(meta.get('agent_path'))


def after_launch(event, inp, role):
    reply = event.get('tool_response')
    if isinstance(reply, str):
        try:
            reply = json.loads(reply)
        except ValueError:
            return {}
    if not isinstance(reply, dict) or reply.get('error') or reply.get('is_error'):
        return {}
    agent = reply.get('agent_id')
    if not isinstance(agent, str) or not agent:
        agent = task_key(reply.get('task_name'))
        if not agent:
            return {}
    turn = event.get('turn_id')
    if turn and sendback_stop.enabled() and role == READER:
        scope = [fingerprint(path) for path in reader_scope.paths_in(inp['message'])]

        def remember(previous):
            known = workers(previous)
            known[agent] = {'turn': turn, 'role': role, 'scope': scope}
            return dict(list(known.items())[-32:])
        session_state.update_json(state_path(event), remember)
    if role == READER:
        delegated_paths.record(dict(event, tool_name='Agent', tool_response=reply,
            tool_input={'subagent_type': 'token-shunt:bulk-reader', 'prompt': inp['message']}))
        return contextual('Wait for the reader. Preserve its confirmed lines with full paths and any gaps.')
    return contextual('Verify the target and report the actual checks performed without pasting the body.')


def fingerprint(value):
    return hashlib.sha256(value.encode()).hexdigest()


def fingerprints(text):
    return {fingerprint(retention.normalize(line)) for line in retention.confirmed_lines(text)}


def worker_stop(event):
    path = state_path(event)
    launches = workers(session_state.read_json(path))
    agent = worker_key(event, launches)
    known = launches.get(agent, {})
    if known.get('role', event.get('agent_type')) != READER:
        return {}
    rec, out = sendback_stop.decide_worker(dict(event, agent_type=sendback_stop.WORKER_AGENT))
    rec['launch_matched'] = bool(known)
    append_record(os.environ.get('SENDBACK_TRIAL_LOG'), rec)
    if out or not known:
        return out
    text = event.get('last_assistant_message')
    if not isinstance(text, str) or len(text) > 16384:
        return {}
    # Compare confirmed lines across turns without persisting worker text.
    facts = retention.check_child_items([text])['usable']
    if any(fingerprint(os.path.realpath(retention.citation(line))) not in known['scope']
           for line in facts):
        if event.get('stop_hook_active'):
            return {}
        return {'decision': 'block', 'reason': 'token-shunt: cite only files from the declared paths block.'}
    hashes = sorted({fingerprint(retention.normalize(line)) for line in facts})

    def finish(previous):
        current = workers(previous)
        if agent not in current or current[agent]['turn'] != known['turn']:
            return None
        current[agent]['facts'] = hashes
        return current

    session_state.update_json(path, finish)
    return {}


def parent_stop(event):
    turn, text = event.get('turn_id'), event.get('last_assistant_message')
    if not turn or event.get('stop_hook_active') or not isinstance(text, str) or not text.strip():
        return {}
    known = workers(session_state.read_json(state_path(event)))
    expected = {h for item in known.values() if item.get('turn') == turn
                for h in item.get('facts', [])}
    missing = expected - fingerprints(text)
    if expected:
        append_record(os.environ.get('SENDBACK_TRIAL_LOG'), {
            'event': 'Stop', 'session_id': event.get('session_id'), 'turn_id': turn,
            'expected_lines': len(expected), 'lost_lines': len(missing),
            'outcome': 'blocked' if missing else 'no_block'})
    if not missing:
        return {}
    return {'decision': 'block', 'reason': 'token-shunt: restore the %d missing confirmed line(s) '
            'from this turn’s reader reports verbatim, including absolute paths.' % len(missing)}


def dispatch(event):
    kind = event.get('hook_event_name')
    if kind in ('SubagentStop', 'Stop') and sendback_stop.enabled():
        return worker_stop(event) if kind == 'SubagentStop' else parent_stop(event)
    if kind not in ('PreToolUse', 'PostToolUse'):
        return {}
    pre = kind == 'PreToolUse'
    tool = event.get('tool_name')
    inp = event.get('tool_input')
    if tool == 'Bash':
        return bash_pre(event) if pre else bash_post(event)
    # CLI 0.179.0 v2 concatenates the namespace and function in hook events.
    if tool in ('spawn_agent', 'collaborationspawn_agent') and isinstance(inp, dict):
        role = role_of(inp)
        if (tool == 'collaborationspawn_agent' and isinstance(inp.get('message'), str)
                and OPAQUE.fullmatch(inp['message'])):
            fallback = {'explorer': READER, 'worker': WRITER}.get(inp.get('agent_type'))
            if not role and fallback and inp.get('task_name') == fallback:
                role = fallback
            if role:
                message = declared_message(event, role, pre)
                if not message:
                    if not pre:
                        return {}
                    marker = 'READER' if role == READER else 'WRITER /absolute/target'
                    return deny("Opaque launch. First run a separate wc -lc -- '/absolute/file' "
                                "# TOKEN_SHUNT_" + marker + " in this turn.")
                inp = dict(inp, message=message)
        if role:
            return launch_check(inp, role) if pre else after_launch(event, inp, role)
    return {}


if __name__ == '__main__':
    _, event = hook_event.read_event('token-shunt: expected a Codex event object')
    try:
        hook_event.observe_cost(event, 'codex')
        result = dispatch(event)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError) as exc:
        if event.get('hook_event_name') == 'PreToolUse':
            hook_event.fail_closed('token-shunt: could not check tool input (%s)' % type(exc).__name__)
        result = {}
    if result or event.get('hook_event_name') in ('SubagentStop', 'Stop'):
        print(json.dumps(result))
