"""Offline checks and summaries for the 29f9f59 pilot. No CLI or model use."""
from collections import Counter, defaultdict
import csv
from decimal import Decimal as D
from itertools import product
from pathlib import Path
from statistics import mean

HERE = Path(__file__).resolve().parent
PROJECTS = ('umiushi', 'click')
PATTERNS = ('single', 'cross')
MODES = ('direct', 'delegated', 'auto')


def load(label, field, levels):
    path = HERE / f'multi-project-{label}-2026-12-20.csv'
    with path.open(encoding='utf-8', newline='') as f:
        rows = list(csv.DictReader(f))
    keys = [(r['project'], r['pattern'], r['repeat'], r[field]) for r in rows]
    assert len(keys) == len(set(keys))
    assert set(keys) == set(product(PROJECTS, PATTERNS, ('1', '2'), levels))
    return rows


def claude():
    rows = load('claude', 'enabled', ('True', 'False'))
    for r in rows:
        assert r['rc'] == '0' and r['verified'] == r['reads'] == r['hooks']
        assert int(r['reads']) == (1 if r['pattern'] == 'single' else 2)
        assert r['predictions'] == r['uncertain'] == (r['reads'] if r['enabled'] == 'True' else '0')
    print('Claude Code fixed responses', len(rows), 'reads', sum(int(r['reads']) for r in rows),
          'predictions', sum(int(r['predictions']) for r in rows))


def credits(r, role):
    inputs, hits, outputs = (int(r[role + '_' + k]) for k in
                             ('input_tokens', 'cached_input_tokens', 'output_tokens'))
    assert 0 <= int(r[role + '_first_cached']) <= hits <= inputs and outputs >= 0
    cost = D(200 * (inputs - hits) + 10 * hits + 1000 * outputs) / 1_000_000
    assert cost == D(r[role + '_credits'])
    return cost


def avg(rows, field):
    return round(mean(D(r[field]) for r in rows), 5) if rows else None


def without_first_hit(r):
    """Change only the price of the parent's first cached input, keeping all calls fixed."""
    return D(r['observed_credits']) + D(r['parent_first_cached']) * 190 / 1_000_000


def codex():
    rows = load('pilot', 'mode', MODES)
    groups = defaultdict(dict)
    for r in rows:
        assert r['unchanged'] == 'True'
        assert sum(credits(r, role) for role in ('parent', 'reader')) == D(r['observed_credits'])
        if int(r['predictions']):
            assert r['prediction'] == 'direct_lower'
            assert [D(r['gap_low']), D(r['gap_high'])] == [D('-3.62667'), D('-3.00336')]
        if r['status'] != 'complete':
            print('excluded from pairs', r['run'], r['status'], r['observed_credits'])
            continue
        assert r['rc'] == '0' and r['source_checked'] == 'True'
        assert r['actual'] == r['mode'] or r['mode'] == 'auto'
        if r['actual'] == 'delegated':
            assert r['matched'] == '1' and r['parent_seen'] == '0'
            assert int(r['checked_lines']) > 0 and r['lost_lines'] == '0'
        else:
            assert r['reader_requests'] == '0'
        groups[r['project'], r['pattern'], r['repeat']][r['mode']] = r
    print('Codex', Counter(r['status'] for r in rows), 'total', sum(D(r['observed_credits']) for r in rows))
    print('predictions per run', Counter(r['predictions'] for r in rows),
          'before wc result', Counter(r['before_wc_result'] for r in rows),
          'shell denials', sum(int(r['shell_denials']) for r in rows))
    print('first request cached', Counter(r['parent_first_cached'] for r in rows))
    print('matched', sum(int(r['matched']) for r in rows),
          'checked lines', sum(int(r['checked_lines']) for r in rows))
    for mode in MODES:
        subset = [g[mode] for g in groups.values() if mode in g]
        scored = [r for r in subset if r['prediction']]
        errors = [abs(D(r['observed_credits']) - D(r['estimate'])) for r in scored]
        hits = sum(D(r['low']) <= D(r['observed_credits']) <= D(r['high']) for r in scored)
        print(mode, Counter(r['actual'] for r in subset), 'mean', avg(subset, 'observed_credits'),
              'seconds', avg(subset, 'seconds'), 'MAE', round(mean(errors), 5) if errors else None,
              'in range', hits, '/', len(scored))
    pairs = [g for g in groups.values() if 'direct' in g and 'delegated' in g]
    for project, pattern in product(PROJECTS, PATTERNS):
        subset = [g for g in pairs if (g['direct']['project'], g['direct']['pattern']) == (project, pattern)]
        auto = [g['auto'] for (p, k, _), g in groups.items() if p == project and k == pattern and 'auto' in g]
        print(project, pattern, 'pairs', len(subset),
              *(avg([g[m] for g in subset], 'observed_credits') for m in MODES[:2]),
              'auto', len(auto), avg(auto, 'observed_credits'))
    direct = [D(g['direct']['observed_credits']) for g in pairs]
    delegated = [D(g['delegated']['observed_credits']) for g in pairs]
    gaps = [x - y for x, y in zip(direct, delegated)]
    print('paired', len(pairs), 'direct lower', sum(x < 0 for x in gaps), 'means',
          round(mean(direct), 5), round(mean(delegated), 5), 'saving %',
          round(100 * (1 - sum(direct) / sum(delegated)), 2))
    adjusted = [[without_first_hit(g[m]) for g in pairs] for m in MODES[:2]]
    print('no initial parent hit, paired means', *(round(mean(a), 5) for a in adjusted),
          'direct lower', sum(x < y for x, y in zip(*adjusted)))
    scored = [(d, g['direct']) for d, g in zip(gaps, pairs) if g['direct']['prediction']]
    print('direction correct', sum(d < 0 for d, _ in scored), 'interval hits',
          sum(D(r['gap_low']) <= d <= D(r['gap_high']) for d, r in scored), '/', len(scored))


if __name__ == '__main__':
    claude()
    codex()
