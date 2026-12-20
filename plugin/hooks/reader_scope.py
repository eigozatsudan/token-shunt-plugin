"""The set of paths one bulk-reader invocation was asked to read.

`check-reader-contract` can count paths but not recognize them, so a second
invocation that re-reads a path from the first passes its gate (section 4 of
reviews/a-suite-failures-9346d19-2026-09-16.md). The declared set is not on
the hook's stdin, but the stdin names the session and the agent, and the
launch prompt is the first user message of that agent's own transcript.

Nothing known means nothing denied: an unreadable transcript, a prompt with
no absolute path, or a named file that does not exist yields an empty scope,
and an empty scope refuses nothing.
"""
import json
import os
import re


# Where the optional scope trial log goes. What this module resolved as the
# declared set cannot be recovered after a run -- `declared_paths` requires the
# files to exist and the eval deletes its fixture tree between modes -- so a
# measurement that wants the product's own reading has to capture it here
# (reviews/scope-prevention-stage1-2026-09-16.md section 7.2).
LOG_ENV = 'SCOPE_TRIAL_LOG'

MAX_LINES = 64          # The launch prompt is the first user row of the file.
MAX_BYTES = 1 << 18
_TRAILING = '.,;:!?)]}>"\'*'
_SIZE = re.compile(r' \((?:[0-9]+ B|size unknown)\)$')


def _unquote(path):
    if len(path) >= 2 and path[0] in ('"', "'", '`') and path[-1] == path[0]:
        return path[1:-1]
    return path


def writer_paths(prompt, label):
    """Absolute paths in the writer's single-path Reference: and Target: fields."""
    found = set()
    for line in prompt.splitlines():
        key, sep, value = line.partition(':')
        if sep and key.strip().lower() == label:
            path = _unquote(value.strip())
            if os.path.isabs(path):
                found.add(os.path.realpath(path))
    return found


def scope_file(event):
    """The transcript of the agent this event belongs to, or None."""
    path, agent = event.get('transcript_path'), event.get('agent_id')
    if not (isinstance(path, str) and path and isinstance(agent, str) and agent):
        return None
    name = 'agent-%s.jsonl' % agent
    if os.path.basename(path) == name:
        return path if os.path.isfile(path) else None
    base = path[:-len('.jsonl')] if path.endswith('.jsonl') else path
    child = os.path.join(base, 'subagents', name)
    return child if os.path.isfile(child) else None


def _text(row):
    message = row.get('message')
    if not isinstance(message, dict) or message.get('role') not in (None, 'user'):
        return None
    content = message.get('content')
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return '\n'.join(b.get('text', '') for b in content
                         if isinstance(b, dict) and isinstance(b.get('text'), str))
    return None


def launch_prompt(event):
    """The text of the first user message in the agent's transcript."""
    path = scope_file(event)
    if not path:
        return None
    try:
        with open(path, encoding='utf-8', errors='replace') as source:
            for _ in range(MAX_LINES):
                line = source.readline(MAX_BYTES)
                if not line:
                    return None
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(row, dict) or row.get('type') != 'user':
                    continue
                return _text(row)
    except OSError:
        return None
    return None


def declared_paths(event):
    """Existing absolute paths named in the launch prompt, resolved."""
    return paths_in(launch_prompt(event))


def paths_in(text):
    if not isinstance(text, str):
        return set()
    lines = text.splitlines()
    # In a contract the question may itself mention files. Only the final
    # paths block declares inputs. Stop at the end of its contiguous rows.
    for i in range(len(lines) - 1, -1, -1):
        if lines[i].strip().lower() == 'paths:':
            found = set()
            for line in lines[i + 1:]:
                raw = line.strip()
                path = _unquote(_SIZE.sub('', raw))
                if not os.path.isabs(path):
                    break
                if os.path.isfile(path):
                    found.add(os.path.realpath(path))
            return found

    found = set()
    for line in lines:
        raw = line.strip()
        size = _SIZE.search(raw)
        path = _unquote(raw[:size.start()] if size else raw)
        if os.path.isabs(path) and (size or os.path.isfile(path)):
            if os.path.isfile(path):
                found.add(os.path.realpath(path))
            continue
        # Older free-form prompts may name several files in prose.
        for token in line.split():
            start = token.find('/')
            if start >= 0:
                candidate = token[start:].strip(_TRAILING).rstrip('`')
                if os.path.isfile(candidate):
                    found.add(os.path.realpath(candidate))
    return found


def scope_reason(scope, path):
    """Why `path` is outside `scope`, or None when it is allowed."""
    if not scope:
        return None
    if os.path.realpath(path) in scope:
        return None
    return ('Read only the paths this invocation was given: %s. This path was '
            'not declared; report partial and let the caller ask for '
            'it in a new one.' % ', '.join(sorted(scope)))


def out_of_scope(event, path):
    return scope_reason(declared_paths(event), path)


def log(rec, path=None):
    """Append one record to the scope trial log, if one was asked for.

    Opt-in and best effort. A hook that is deciding a Read must not fail, or
    decide differently, because telemetry could not be written.
    """
    from hook_log import append_record
    append_record(path or os.environ.get(LOG_ENV), rec)
