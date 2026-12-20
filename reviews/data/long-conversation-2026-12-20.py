"""Recheck per-role credits and cumulative costs from the two conversation archives."""
from collections import defaultdict
from decimal import Decimal as D
from pathlib import Path
from statistics import mean
import csv

HERE = Path(__file__).resolve().parent


def data(name):
    with (HERE / name).open(encoding='utf-8', newline='') as f:
        return list(csv.DictReader(f))


def summarize(name, rows, arms, turns, pairs):
    series = defaultdict(dict)
    for r in rows:
        key = r['arm'], int(r['turn'])
        assert key not in series[r['pair']]
        series[r['pair']][key] = D(r['cost'])
    assert len(series) == pairs and all(len(x) == 2 * turns for x in series.values())
    print(name, 'turn, mean cumulative cost by arm, pairs where second arm costs less')
    for t in range(1, turns + 1):
        totals = [[sum(pair[arm, i] for i in range(1, t + 1)) for arm in arms]
                  for pair in series.values()]
        print(t, *(round(mean(a), 6) for a in zip(*totals)), sum(a > b for a, b in totals))


def main():
    rows = data('long-conversation-2026-12-20.csv')
    for r in rows:
        for role in ('parent', 'reader'):
            x, c, y = (int(r[role + '_' + k]) for k in
                       ('input_tokens', 'cached_input_tokens', 'output_tokens'))
            assert 0 <= c <= x and y >= 0
            assert D(r[role + '_cost']) == D(200 * (x - c) + 10 * c + 1000 * y) / 1000000
        assert D(r['cost']) == D(r['parent_cost']) + D(r['reader_cost'])
        if int(r['turn']) > 1:
            assert r['parent_requests'] == '1' and r['reader_requests'] == '0'
    print('Codex total', sum(D(r['cost']) for r in rows))
    for case in ('umiushi-short', 'umiushi-wide'):
        subset = [r for r in rows if r['case'] == case]
        summarize(case, subset, ('direct', 'delegated'), 12, 2)
        for arm in ('direct', 'delegated'):
            later = [r for r in subset if r['arm'] == arm and int(r['turn']) >= 3]
            print(arm, 'turns 3-12 average cost, input, cached input',
                  *(mean(D(x[k]) for x in later) for k in
                    ('cost', 'parent_input_tokens', 'parent_cached_input_tokens')))
    old = data('multiturn-context-2026-09-18-turns.csv')
    assert all(r['completed'] == '1' for r in old)
    summarize('Claude, historical USD', [dict(r, pair=r['run'], arm=r['mode']) for r in old],
              ('direct', 'auto'), 5, 14)


if __name__ == '__main__':
    main()
