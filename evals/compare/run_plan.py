"""Resolve a comparison before billing and match saved measurements on resume."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys


HERE = Path(__file__).resolve().parent


def selection(raw):
    if not raw:
        return set()
    values = set(raw.split(','))
    if '' in values:
        raise ValueError('empty selection in ' + raw)
    return values


def arm(name):
    raw = os.environ.get(name) or '0'
    if not (raw.isascii() and raw.isdecimal()):
        raise ValueError(name + ' must be a whole number: ' + raw)
    return int(raw)


def plugin_digest():
    root = HERE.parents[1] / 'plugin'
    if not root.is_dir():
        return None
    digest = hashlib.sha256()
    for path in sorted(root.rglob('*')):
        if not path.is_file() or '__pycache__' in path.parts or path.suffix in ('.pyc', '.pyo'):
            continue
        digest.update(str(path.relative_to(root)).encode() + b'\0')
        digest.update(bytes([path.stat().st_mode & 0o111]))
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def plan(catalog, only, suite, modes, slots):
    ids, modes, slots = map(selection, (only, modes, slots))
    sendback = os.environ.get('SENDBACK') or 'off'
    if sendback not in ('on', 'off'):
        raise ValueError('SENDBACK must be on or off')
    raw = Path(catalog).read_bytes()
    cases = json.loads(raw)['cases']
    planned, required = [], []
    followups = 0
    for case in cases:
        cid = case['id']
        group = case.get('suite')
        root = case.get('external_root')
        for mode in case['modes']:
            pair = {'case': cid, 'mode': mode}
            if group != 'X':
                required.append(pair)
            if (group == 'X' and suite != 'X') or (suite and group != suite):
                continue
            if root and not os.path.isdir(os.environ.get(root, '')):
                continue
            if (ids and cid not in ids) or (modes and mode not in modes):
                continue
            if slots and cid + '/' + mode not in slots:
                continue
            planned.append(pair)
            followups += len(case.get("prompt_turns") or [])
    missing = ((ids - {p['case'] for p in planned}) |
               (modes - {p['mode'] for p in planned}) |
               (slots - {p['case'] + '/' + p['mode'] for p in planned}))
    if not planned or missing:
        raise ValueError('no cases match requested selection: ' + ', '.join(sorted(missing)))
    if len(planned) != len({(p['case'], p['mode']) for p in planned}):
        raise ValueError('duplicate planned case/mode')
    try:
        revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=HERE,
                                           stderr=subprocess.DEVNULL, text=True).strip()
    except (OSError, subprocess.CalledProcessError):
        revision = None
    return dict(planned=planned, required=required, sendback=sendback,
                case_runs=len(planned), probe_calls=2, followup_calls=followups,
                session_budget_bytes=arm('SESSION_BUDGET_BYTES'),
                worker_msg_cap=arm('WORKER_MSG_CAP'), revision=revision,
                plugin_sha256=plugin_digest(), catalog_sha256=hashlib.sha256(raw).hexdigest())


def measured(result):
    if result['verdict'] not in ('pass', 'fail'):
        return False
    checks = result.get('checks', {})
    return all(checks.get(key) is not False for key in
               ('run', 'transcript', 'spec', 'prompt_mechanism', 'gold_input'))


def completed(root, expected):
    wanted = {(p['case'], p['mode']) for p in expected['planned']}
    count = 0
    for path in Path(root).glob('*/summary.json'):
        try:
            summary = json.loads(path.read_bytes())
            if summary.get('errors') or any(summary.get(key) != expected[key] for key in
                    ('sendback', 'session_budget_bytes', 'worker_msg_cap',
                     'plugin_sha256', 'catalog_sha256', 'revision')):
                continue
            # A measured quality failure counts. Missing measurements do not.
            actual = {(cid, mode): result for cid, case in summary['cases'].items()
                      for mode, result in case['modes'].items()}
            if actual.keys() == wanted and all(map(measured, actual.values())):
                count += 1
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
    return count


if __name__ == '__main__':
    try:
        if sys.argv[1] == '--count':
            print(completed(sys.argv[2], json.load(sys.stdin)))
        else:
            print(json.dumps(plan(*sys.argv[1:])))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print('FAIL: ' + str(exc), file=sys.stderr)
        sys.exit(1)
