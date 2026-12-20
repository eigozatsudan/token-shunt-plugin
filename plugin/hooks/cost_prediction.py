"""Offline reference costs at a read decision. Never supplies a hook decision."""
import hashlib
import os
import re
import time

from hook_log import append_record


# Min, mean, max per completed comparison arm, in millionths of a unit.
# The observed extrema are not confidence bounds. See reviews/data:
# umiushi-codex-cost-2026-12-20.csv (fixed arms, n=2 each) and
# django-dose-2026-09-17.csv (all 80 pairs, including unsuccessful trials).
REFERENCES = {
    'codex': ('astra-standard-20261220', 'credits',
              (3581200, 3692750, 3804300), (6807660, 7007765, 7207870)),
    'claude': ('django-direct-auto-20260917', 'usd',
               (51100, 89541.25, 269800), (64600, 137607.5, 320900)),
}


def setting(name, maximum):
    value = os.environ.get('TOKEN_SHUNT_COST_' + name)
    if value is None:
        return None
    if not re.fullmatch('[0-9]{1,9}', value) or int(value) > maximum:
        raise ValueError(name)
    return int(value)


def forecast(client):
    reference, unit, direct, delegated = REFERENCES[client]
    record = dict(reference=reference, unit=unit,
                  direct=[x / 1e6 for x in direct], delegated=[x / 1e6 for x in delegated],
                  prediction='uncertain')
    try:
        tokens = setting('RETAINED_TOKENS', 10000000)
        calls = setting('REQUESTS', 1000000)
        hit = setting('CACHED_PERCENT', 100)
    except ValueError:
        return dict(record, reason='invalid_scenario')
    if any(x is not None for x in (tokens, calls, hit)):
        if client != 'codex' or tokens is None or calls is None:
            return dict(record, reason='unsupported_or_incomplete_scenario')
    # Only the additional parent context carried into later requests is
    # priced here. All other later work is assumed identical on both arms.
    volume = (tokens or 0) * (calls or 0)
    low, high = (10, 200) if hit is None else ((20000 - 190 * hit) / 100,) * 2
    lo = direct[0] - delegated[2] + volume * low
    hi = direct[2] - delegated[0] + volume * high
    record.update(retained_tokens=tokens, requests=calls or 0, cached_percent=hit,
                  direct_minus_delegated=[lo / 1e6, hi / 1e6])
    if lo > 0:
        record['prediction'] = 'direct_higher'
    elif hi < 0:
        record['prediction'] = 'direct_lower'
    return record


def record_event(event, client, target):
    if not os.path.isabs(target) or event.get('hook_event_name') != 'PreToolUse':
        return
    if event.get('agent_id') or event.get('agent_type') in (
            'token-shunt:bulk-reader', 'token-shunt:code-writer',
            'token_shunt_reader', 'token_shunt_writer'):
        return
    tool = event.get('tool_name')
    inp = event.get('tool_input') or {}
    if client == 'codex':
        command = inp.get('command')
        if tool != 'Bash' or not isinstance(command, str) or not re.match(
                r'^\s*wc[ \t]+-(?:lc|cl|c)[ \t]+', command):
            return
        if '# TOKEN_SHUNT_WRITER' in command:
            return
        trigger = 'size_check'
    elif tool == 'Read':
        trigger = 'range' if inp.get('limit') else 'read'
    elif tool in ('Agent', 'Task') and inp.get('subagent_type') == 'token-shunt:bulk-reader':
        trigger = 'reader_launch'
    else:
        return

    row = forecast(client)
    row.update(schema=1, timestamp_ns=time.time_ns(), client=client, trigger=trigger)
    for key in ('session_id', 'turn_id', 'tool_use_id'):
        value = event.get(key)
        if isinstance(value, str) and value:
            row[key + '_hash'] = hashlib.sha256(value.encode()).hexdigest()[:24]
    append_record(target, row)
