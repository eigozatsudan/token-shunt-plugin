"""Stdin/stdout plumbing shared by the Python PreToolUse enforcement hooks.

`check-file-size` and `check-agent-model` both read one JSON object from
stdin and answer with either nothing (pass) or one deny decision. Both did
that with `jq` until 2026-09-20; keeping the replacement in one module is
what stops the two copies drifting once they are ordinary Python.

Every parse failure exits 2 with stdout untouched: a hook that cannot read
its own event must not let the call through.
"""
import json
import os
import sys


def fail_closed(message):
    """Refuse the call: diagnostic on stderr, empty stdout, exit 2."""
    _write(sys.stderr, message + '\n')
    raise SystemExit(2)


def _write(stream, text):
    """Write UTF-8 whatever the locale is.

    The hooks run with whatever environment the harness has, and the deny
    wordings carry non-ASCII from `reader-call-contract`; an encoding error
    here would drop the decision, not just the character.
    """
    buffer = getattr(stream, 'buffer', None)
    if buffer is None:
        stream.write(text)
    else:
        buffer.write(text.encode('utf-8'))
    stream.flush()


def read_event(message, valid=None):
    """Return (raw stdin bytes, the one JSON object on stdin).

    `valid` is an extra predicate on the parsed object; a false answer is
    the same fail-closed exit as malformed JSON, with the same diagnostic.
    """
    raw = sys.stdin.buffer.read()
    try:
        # jq accepts the NaN/Infinity literals its input may carry, and
        # json.loads accepts them too; leaving that alone keeps this
        # parser from refusing an event the bash hooks let through.
        event = json.loads(raw.decode('utf-8'))
    except Exception:
        fail_closed(message)
    if not isinstance(event, dict):
        fail_closed(message)
    if valid is not None and not valid(event):
        fail_closed(message)
    return raw, event


def write_deny(reason):
    """Emit the PreToolUse deny decision (the hook's only stdout output)."""
    _write(sys.stdout, json.dumps(
        {'hookSpecificOutput': {'hookEventName': 'PreToolUse',
                                'permissionDecision': 'deny',
                                'permissionDecisionReason': reason}},
        ensure_ascii=False, separators=(',', ':')) + '\n')


def observe_cost(event, client):
    """Opt-in telemetry must not affect decisions, even if its module is missing."""
    target = os.environ.get('TOKEN_SHUNT_COST_LOG')
    if target:
        try:
            from cost_prediction import record_event
            record_event(event, client, target)
        except Exception:
            pass
