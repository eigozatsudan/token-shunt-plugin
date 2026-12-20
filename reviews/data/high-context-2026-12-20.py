"""Offline audit of large-context Codex forks. Does not contact a model."""
from collections import Counter, defaultdict
import csv
from decimal import Decimal as D
from io import StringIO
from itertools import product
from pathlib import Path
import runpy
from statistics import mean

HERE = Path(__file__).resolve().parent
ASTRA = 'gpt-6.3-astra'
LUNA = 'gpt-6-luna'
PRICES = {ASTRA: (200, 10, 1000), LUNA: (D('2.5'), D('0.25'), D('12.5'))}
EFFORTS = ('high', 'xhigh')
MODES = ('direct', 'same', 'mixed')
REPS = (1, 2)


def data(filename):
    with (HERE / filename).open(encoding='utf-8', newline='') as f:
        return list(csv.DictReader(f))


def price(call):
    x, c, y, r = [int(call[k]) for k in ('input_tokens', 'cached_input_tokens',
                                         'output_tokens', 'reasoning_output_tokens')]
    assert 0 <= c <= x and 0 <= r <= y
    a, b, d = PRICES[call['model']]
    cost = D((x - c) * a + c * b + y * d) / 1000000
    assert cost == D(call['credits'])
    return cost


def load():
    summaries = data('high-context-2026-12-20.csv')
    calls = data('high-context-requests-2026-12-20.csv')
    by_run = defaultdict(list)
    for call in calls:
        by_run[int(call['run'])].append(call)
    assert len(summaries) == 13 and set(by_run) == {int(r['n']) for r in summaries} == set(range(13))
    groups = {}
    for r in summaries:
        n = int(r['n'])
        mode, effort = r['mode'], r['effort']
        assert r['rc'] == '0' and r['complete'] == 'True'
        assert (mode == 'seed') == (n == 0)
        child = mode in ('same', 'mixed')
        assert int(r['matched']) == int(child)
        assert (int(r['checked']) > 0) == child and int(r['lost']) == 0
        assert int(r['denials']) == 0
        assert {c['role'] for c in by_run[n]} == ({'parent', 'reader'} if child else {'parent'})
        for role in ('parent', 'reader'):
            part = [c for c in by_run[n] if c['role'] == role]
            assert [int(c['request']) for c in part] == list(range(1, 1 + len(part)))
            for c in part:
                assert c['model'] == (LUNA if role == 'reader' and mode == 'mixed' else ASTRA)
                assert c['effort'] == (effort if role == 'parent' else 'medium')
                if role == 'parent':
                    assert int(c['input_tokens']) >= D('.6') * max(272000, int(c['window']))
            assert sum(price(c) for c in part) == D(r[role + '_cost'])
            r[role + '_requests'] = len(part)
            if role == 'parent':
                assert r['first_input'] == part[0]['input_tokens']
                assert r['first_hits'] == part[0]['cached_input_tokens']
                r['first_cost'] = price(part[0])
                r['parent_after_first'] = D(r['parent_cost']) - r['first_cost']
        assert D(r['cost']) == D(r['parent_cost']) + D(r['reader_cost'])
        if n:
            assert r['source_checked'] == 'True'
            groups[effort, mode, int(r['rep'])] = r
    assert set(groups) == set(product(EFFORTS, MODES, REPS))
    return summaries, groups, calls


def avg(rows, key='cost'):
    return mean(D(r[key]) for r in rows)


def show(summaries, groups, calls):
    print('credits all, forks only', sum(price(c) for c in calls), sum(D(r['cost']) for r in groups.values()))
    print('parent first input range', min(int(r['first_input']) for r in groups.values()),
          max(int(r['first_input']) for r in groups.values()))
    print('first parent cache hits', Counter(r['first_hits'] for r in groups.values()))
    print('first input as % of reported window',
          *(round(100 * f(int(c['input_tokens']) / int(c['window']) for c in calls
                           if c['run'] != '0' and c['role'] == 'parent' and c['request'] == '1'), 2)
            for f in (min, max)))
    later = [c for c in calls if c['role'] == 'parent' and int(c['request']) > 1]
    hits = sum(int(c['cached_input_tokens']) for c in later)
    print('later parent requests, % input cached, cached credits per request', len(later),
          round(100 * hits / sum(int(c['input_tokens']) for c in later), 4),
          round(hits * PRICES[ASTRA][1] / 1e6 / len(later), 5))
    print('mean parent credits: uncached input, cached input, output')
    for mode in MODES:
        numbers = {r['n'] for r in groups.values() if r['mode'] == mode}
        parent = [c for c in calls if c['run'] in numbers and c['role'] == 'parent']
        inputs, cached, outputs = (sum(int(c[k]) for c in parent)
                                   for k in ('input_tokens', 'cached_input_tokens', 'output_tokens'))
        parts = [D(tokens * rate) / 1000000 / len(numbers)
                 for tokens, rate in zip((inputs - cached, cached, outputs), PRICES[ASTRA])]
        assert sum(parts) == avg([r for r in groups.values() if r['mode'] == mode], 'parent_cost')
        print(mode, *parts)
    print('child first inputs', [int(c['input_tokens']) for c in calls
                                 if c['role'] == 'reader' and c['request'] == '1'])
    print('forecast rows', sum(int(r['predictions']) for r in summaries),
          'confirmed lines', sum(int(r['checked']) for r in summaries))
    fields = ('first_cost', 'parent_after_first', 'reader_cost', 'cost', 'seconds', 'parent_requests')
    print('means', *fields)
    for level in (*EFFORTS, 'combined'):
        by_mode = {mode: [r for (e, m, i), r in groups.items()
                          if m == mode and level in ('combined', e)] for mode in MODES}
        for mode, subset in by_mode.items():
            print(level, mode, *(round(avg(subset, key), 5) for key in fields),
                  'issues', [r['n'] for r in subset if r['issue']])
        for base in ('direct', 'same'):
            diff = 100 * (avg(by_mode['mixed']) / avg(by_mode[base]) - 1)
            gaps = [D(groups[e, 'mixed', i]['cost']) - D(groups[e, base, i]['cost'])
                    for e, i in product(EFFORTS, REPS) if level in ('combined', e)]
            print('mixed vs', base, round(diff, 3), '% paired gaps', *(str(g) for g in gaps))
    # Reprice an identical history prefix only. This is a sensitivity check.
    seed = next(r for r in summaries if r['mode'] == 'seed')
    if all(int(r['first_hits']) == 0 for r in groups.values()):
        discount = D(seed['first_input']) * 190 / 1000000
        print('hypothetical common cache discount per fork', discount)
        for mode in MODES:
            subset = [r for (e, m, i), r in groups.items() if m == mode]
            print(mode, 'hypothetical mean', avg(subset) - discount)


def assess(groups):
    # Compare only the preselected low-cost reader to direct. Same-model is a control.
    judge = runpy.run_path(str(HERE.parents[1] / 'scripts/assess-delegation.py'))
    buf = StringIO()
    writer = csv.writer(buf)
    writer.writerow(judge['FIELDS'])
    for (effort, mode, pair), r in groups.items():
        if mode == 'same':
            continue
        outcome = 'wrong' if r['issue'] else 'correct'
        writer.writerow([effort, pair, 'direct' if mode == 'direct' else 'delegated',
                         1, r['cost'], outcome])
    buf.seek(0)
    for key, result in judge['evaluate'](buf, 1).items():
        print(key, result['decision'], 'cheaper', result['cheaper_delegated'], '/',
              result['complete_pairs'], 'p_cost', result['p_cost'], 'new errors', result['new_errors'])


if __name__ == '__main__':
    summary, groups, calls = load()
    show(summary, groups, calls)
    assess(groups)
