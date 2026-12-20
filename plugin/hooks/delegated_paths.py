"""Lock A: a path handed to a worker stops being the parent's to Read.

Design: reviews/delegated-read-lock-design-2026-09-17.md section 2.

`check-file-size` passes a targeted Read on purpose -- the step 4 edit
contract needs one -- so the skill was the only thing asking the parent not
to read what it had delegated, and with the wording pinned 13 of 60 delegate
arms still did (reviews/parent-no-read-rate-2026-09-17.md).

Two halves. The launch records the absolute paths it handed over, keyed by
session. The parent's later Read of one of them is denied; the worker's is
not, because the worker shares the session and denying it would deny the
delegation itself.

Nothing known means nothing denied, the rule `reader_scope` already follows:
an unwritable or unparsable state, or a prompt with no usable path yields
an empty set. A declared writer target may still be awaiting creation. A
lock that fails closed would break every Read in the session over a
tempfile.

This prevents; it does not judge. Whether the answer came from the worker is
`parent_no_read`'s question, in the eval.
"""
import json
import os
from pathlib import Path
import sys

import reader_scope
import session_state
from worker_launch import WORKERS, TOOLS, launched

DENY = ('%s is already with a worker. Use its report when available. If you need more from this file, start a new worker '
        'call with the same path -- do not read it here to check, to '
        'finish, or because it is small enough to pass.')


def state_root(root=None):
    # Imported here, not at module scope: `tempfile` pulls in `shutil`
    # and `hashlib` loads `_hashlib`, together about 10 ms of the ~38 ms
    # a hook invocation costs, and most invocations never build a state
    # path at all (reviews/hook-startup-cost-2026-09-20.md).
    import tempfile
    return Path(root) if root else (
        Path(tempfile.gettempdir()) / ('token-shunt-delegated-%s' % os.getuid()))


def state_file(session, root=None):
    """Where this session's locked paths live, or None if unusable."""
    import hashlib
    if not isinstance(session, str) or not session:
        return None
    base = state_root(root)
    try:
        base.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = base.lstat()
        if base.is_symlink() or info.st_uid != os.getuid() or info.st_mode & 0o077:
            return None
    except OSError:
        return None
    return base / (hashlib.sha256(session.encode()).hexdigest() + '.json')


def _roles(stored):
    # Existing sessions stored a list; each entry had a full Read lock.
    if isinstance(stored, list):
        return {p: 'input' for p in stored if isinstance(p, str)}
    if isinstance(stored, dict):
        return {p: role for p, role in stored.items() if role in ('input', 'target')}
    return {}


def locked(session, root=None):
    """All recorded paths, including writer targets."""
    return set(_roles(session_state.read_json(state_file(session, root))))


def record(event, root=None):
    """Lock the paths a successful worker launch carried. Returns the set."""
    if not isinstance(event, dict) or event.get('tool_name') not in TOOLS:
        return set()
    inp = event.get('tool_input')
    if not isinstance(inp, dict) or inp.get('subagent_type') not in WORKERS:
        return set()
    if not launched(event.get('tool_response')):
        return set()
    prompt = inp.get('prompt')
    if not isinstance(prompt, str):
        return set()
    targets = set()
    paths = None
    if inp['subagent_type'] == 'token-shunt:code-writer':
        references = reader_scope.writer_paths(prompt, 'reference')
        declared = reader_scope.writer_paths(prompt, 'target')
        if references or declared:
            paths = {p for p in references | declared if os.path.isfile(p)}
        if len(declared) == 1:
            paths.update(declared)
            targets = declared - references
    if paths is None:
        paths = reader_scope.paths_in(prompt)
    if not paths:
        return set()

    def merge(stored):
        roles = _roles(stored)
        for path in paths:
            if path in targets:
                roles.setdefault(path, 'target')
            else:
                roles[path] = 'input'
        return roles

    source = state_file(event.get('session_id'), root)
    return paths if session_state.update_json(source, merge) else set()


def is_parent(event):
    # --agent also sets agent_type for the main thread. Preserve the
    # exemption for our two workers if a CLI omits their agent_id.
    return not event.get('agent_id') and event.get('agent_type') not in WORKERS


def deny_reason(event, root=None):
    """Why this Read is refused, or None when it is allowed."""
    if not isinstance(event, dict) or event.get('tool_name') != 'Read':
        return None
    # The worker shares the session. Its Read is the delegation working.
    if not is_parent(event):
        return None
    inp = event.get('tool_input')
    if not isinstance(inp, dict):
        return None
    target = inp.get('file_path')
    if not isinstance(target, str) or not target:
        return None
    try:
        if not os.path.isabs(target) and 'cwd' in event:
            cwd = event['cwd']
            if not isinstance(cwd, str) or not os.path.isabs(cwd):
                return None
            target = os.path.join(cwd, target)
        resolved = os.path.realpath(target)
    except OSError:
        return None
    roles = _roles(session_state.read_json(state_file(event.get('session_id'), root)))
    if resolved not in roles:
        return None
    if roles[resolved] == 'target':
        if all(type(inp.get(k)) is int and inp[k] > 0 for k in ('offset', 'limit')):
            return None
        return ('%s is a writer target. Use offset and limit to read the lines '
                'needed for verification or an edit.' % target)
    return DENY % target


def _load(raw):
    try:
        event = json.loads(raw)
    except (ValueError, TypeError):
        return None
    return event if isinstance(event, dict) else None


def launch_main(raw, root=None):
    """PostToolUse on Agent|Task: record, say nothing."""
    event = _load(raw)
    if event is not None:
        try:
            record(event, root)
        except Exception:
            pass                   # a lock that cannot be written denies nothing
    return ''


def read_main(raw, root=None):
    """PreToolUse on Read: deny a delegated path, else say nothing."""
    event = _load(raw)
    if event is None:
        return ''
    try:
        reason = deny_reason(event, root)
    except Exception:
        return ''
    if not reason:
        return ''
    return json.dumps({'hookSpecificOutput': {
        'hookEventName': 'PreToolUse',
        'permissionDecision': 'deny',
        'permissionDecisionReason': 'token-shunt: ' + reason}})


def main(which, stdin=None, stdout=None):
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    out = (read_main if which == 'read' else launch_main)(stdin.read())
    if out:
        stdout.write(out)
    return 0
