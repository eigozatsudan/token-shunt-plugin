"""Offline verification of the matched, 12-turn Codex experiment. No model calls."""
from collections import Counter, defaultdict
import csv
from decimal import Decimal as D
from io import StringIO
from itertools import product
from pathlib import Path
import runpy
from statistics import mean

HERE = Path(__file__).resolve().parent
PARENT, LUNA = 'gpt-6.3-astra', 'gpt-6-luna'
RATES = {PARENT: (200, 10, 1000), LUNA: (D('2.5'), D('0.25'), D('12.5'))}
SCOPES = ('short', 'wide')
MODES = ('direct', 'same', 'mixed')
REPEATS = (1, 2)
TURNS = 12


def price(row, role, model):
    tokens, hits, out = (int(row[role + '_' + key]) for key in
                         ('input_tokens', 'cached_input_tokens', 'output_tokens'))
    assert 0 <= int(row[role + '_first_cached']) <= hits <= tokens and out >= 0
    a, b, c = RATES[model]
    return D((tokens - hits) * a + hits * b + out * c) / 1000000


def load():
    groups = defaultdict(dict)
    with (HERE / 'mixed-model-2026-12-20.csv').open(encoding='utf-8', newline='') as f:
        for row in csv.DictReader(f):
            mode, turn = row['mode'], int(row['turn'])
            group = groups[row['case'], mode, int(row['pair'])]
            assert turn not in group
            group[turn] = row
            assert row['rc'] == '0' and row['parent_model'] == PARENT
            reader = (PARENT if mode == 'same' else LUNA) if turn == 1 and mode != 'direct' else ''
            assert row['reader_model'] == reader
            if turn == 1:
                assert row['source_checked'] == 'True'
                assert int(row['matched']) == bool(reader)
                assert (int(row['checked_lines']) > 0) == bool(reader)
                assert row['lost_lines'] == '0'
            else:
                assert row['parent_requests'] == '1'
            if not reader:
                assert row['reader_requests'] == '0' and D(row['reader_cost']) == 0
            for role in ('parent', 'reader'):
                assert price(row, role, row[role + '_model'] or PARENT) == D(row[role + '_cost'])
            assert D(row['cost']) == D(row['parent_cost']) + D(row['reader_cost'])
    assert set(groups) == set(product(SCOPES, MODES, REPEATS))
    assert all(set(g) == set(range(1, TURNS + 1)) for g in groups.values())
    return groups


def cumulative(group, turn=TURNS):
    return sum(D(group[t]['cost']) for t in range(1, turn + 1))


def report(groups):
    print('Total credits', sum(cumulative(g) for g in groups.values()))
    for size, mode in product(SCOPES, MODES):
        pair = [groups[size, mode, i] for i in REPEATS]
        first = [g[1] for g in pair]
        print(size, mode, 'T1 parent/reader, seconds',
              *(mean(D(r[k]) for r in first) for k in ('parent_cost', 'reader_cost', 'seconds')))
        print('mean cumulative T1/2/5/8/12', *(mean(cumulative(g, t) for g in pair)
                                               for t in (1, 2, 5, 8, 12)))
        print('T12 if parent first request had no cache hit',
              mean(cumulative(g) + D(g[1]['parent_first_cached']) * 190 / 1000000 for g in pair))
        print('per conversation T12', *(cumulative(g) for g in pair))
    for mode in MODES:
        subset = [g for (s, m, i), g in groups.items() if m == mode]
        print(mode, 'mean T1, mean T12', mean(cumulative(g, 1) for g in subset),
              mean(cumulative(g) for g in subset), 'initial', Counter(g[1]['outcome'] for g in subset),
              'later', Counter(r['outcome'] for g in subset for t, r in g.items() if t > 1))
        print('total first cached, mean reader and parent cost T1',
              sum(int(g[1]['parent_first_cached']) for g in subset),
              *(mean(D(g[1][k]) for g in subset) for k in ('reader_cost', 'parent_cost')))
    for size in SCOPES:
        for baseline in ('direct', 'same'):
            ratios = []
            for t in (1, TURNS):
                x, y = [sum(cumulative(groups[size, m, i], t) for i in REPEATS)
                        for m in (baseline, 'mixed')]
                ratios.append(round((1 - y / x) * 100, 2))
            print(size, 'mixed savings % vs', baseline, 'T1/T12', *ratios)


def assess(groups):
    # Direct is the operational alternative. The same-model arm is a descriptive control.
    judge = runpy.run_path(str(HERE.parents[1] / 'scripts/assess-delegation.py'))
    buf = StringIO()
    writer = csv.writer(buf)
    writer.writerow(judge['FIELDS'])
    for (scope, mode, pair), group in groups.items():
        if mode == 'same':
            continue
        for t, r in group.items():
            writer.writerow([scope, pair, 'direct' if mode == 'direct' else 'delegated',
                             t, r['cost'], r['outcome']])
    buf.seek(0)
    for scope, result in judge['evaluate'](buf, TURNS).items():
        print(scope, result)


if __name__ == '__main__':
    data = load()
    report(data)
    assess(data)
