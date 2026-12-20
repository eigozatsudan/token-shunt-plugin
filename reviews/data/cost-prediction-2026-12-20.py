"""Recompute the frozen trial scores and check the scenario formula offline."""
from collections import Counter, defaultdict
from decimal import Decimal as D
from itertools import product
import os
from pathlib import Path
import runpy
from statistics import mean
import sys
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / 'plugin/hooks'))
from cost_prediction import forecast

prior = runpy.run_path(str(HERE / 'parent-read-cost-2026-12-20.py'))
rows = prior['rows']


def reference(data):
    return [min(data), mean(data), max(data)]


def score_codex():
    base = forecast('codex')
    history = rows('umiushi-codex-cost-2026-12-20.csv')
    for arm in ('direct', 'delegated'):
        costs = [D(r['credits']) for r in history if r['arm'] == 'fixed_' + arm]
        assert reference(costs) == list(map(D, map(str, base[arm])))
    trials = rows('cost-prediction-2026-12-20.csv')
    groups = defaultdict(dict)
    completed = defaultdict(list)
    total = D(0)
    for r in trials:
        arm = r['arm']
        assert r['unchanged'] == r['source_checked'] == r['before_wc_result'] == 'True'
        assert r['predictions'] == '1' and r['prediction'] == base['prediction']
        assert [float(r[k]) for k in ('low', 'estimate', 'high')] == base[arm]
        assert [float(r[k]) for k in ('gap_low', 'gap_high')] == base['direct_minus_delegated']
        assert int(r['matched']) == (arm == 'delegated') == (int(r['reader_requests']) > 0)
        for role in ('parent', 'reader'):
            assert prior['price'](r, role) == D(r[role + '_credits'])
        cost = D(r['observed_credits'])
        assert cost == D(r['parent_credits']) + D(r['reader_credits'])
        total += cost
        key = r['task'], r['repeat']
        assert arm not in groups[key]
        groups[key][arm] = r
        if r['status'] == 'complete':
            assert r['rc'] == '0'
            if arm == 'delegated':
                assert int(r['checked_lines']) > 0 and r['lost_lines'] == '0'
            completed[arm].append(r)
    assert set(groups) == set(product(('short', 'symbol', 'spread'), ('1', '2')))
    assert all(set(g) == {'direct', 'delegated'} for g in groups.values())
    print('Codex', Counter(r['status'] for r in trials), 'total including failures', total)
    for arm, subset in completed.items():
        observed = [D(r['observed_credits']) for r in subset]
        errors = [abs(x - D(r['estimate'])) for x, r in zip(observed, subset)]
        hits = sum(D(r['low']) <= x <= D(r['high']) for x, r in zip(observed, subset))
        print(arm, len(subset), 'mean', round(mean(observed), 6), 'MAE', round(mean(errors), 6),
              'in range', hits)
    pairs = []
    for key, group in sorted(groups.items()):
        a, b = group['direct'], group['delegated']
        if a['status'] != 'complete' or b['status'] != 'complete':
            continue
        x, y = D(a['observed_credits']), D(b['observed_credits'])
        gap = x - y
        actual = 'direct_lower' if gap < 0 else 'direct_higher' if gap > 0 else 'tie'
        pairs.append((x, y, a['prediction'] == actual, x < y,
                      D(a['gap_low']) <= gap <= D(a['gap_high'])))
        print(*key, x, y, gap)
    direct, delegated, correct, baseline, coverage = zip(*pairs)
    print('paired', len(pairs), mean(direct), mean(delegated), mean(direct) - mean(delegated),
          'correct', sum(correct), 'always direct', sum(baseline), 'gap in range', sum(coverage))


def score_claude():
    base = forecast('claude')
    history = rows('django-dose-2026-09-17.csv')
    heldout = rows('subthreshold-cost-2026-09-18.csv')
    assert len(history) == 80 and len(heldout) == 40
    assert not {r['run'] for r in history}.intersection(r['run'] for r in heldout)
    for arm, mode in [('direct', 'direct'), ('delegated', 'auto')]:
        key = mode + '_cost_usd'
        limits = reference([D(r[key]) for r in history])
        assert limits == list(map(D, map(str, base[arm])))
        costs = [D(r[key]) for r in heldout]
        print('Claude', mode, 'mean', mean(costs), 'in range',
              sum(limits[0] <= c <= limits[2] for c in costs),
              'passed', sum(int(r[mode + '_pass']) for r in heldout))
    print('Claude', len(heldout), base['prediction'], 'direct cheaper',
          sum(D(r['direct_cost_usd']) < D(r['auto_cost_usd']) for r in heldout))


def scenarios():
    gaps = prior['measured_gaps']()
    counts = Counter()
    for tokens, calls, hit in product([0, 1000, 10000, 100000], [0, 1, 5, 20, 40],
                                      [None, 0, 50, 90, 95, 100]):
        env = dict(TOKEN_SHUNT_COST_RETAINED_TOKENS=str(tokens),
                   TOKEN_SHUNT_COST_REQUESTS=str(calls))
        if hit is not None:
            env['TOKEN_SHUNT_COST_CACHED_PERCENT'] = str(hit)
        with patch.dict(os.environ, env, clear=True):
            got = forecast('codex')
        expected = prior['scenario'](gaps, tokens, calls, hit)
        assert got['prediction'] == expected['scenario_only']
        assert got['direct_minus_delegated'] == list(map(float, expected['direct_minus_delegated']))
        counts[got['prediction']] += 1
    print('Scenario checks', counts)


if __name__ == '__main__':
    with patch.dict(os.environ, clear=True):
        score_codex()
        score_claude()
        scenarios()
