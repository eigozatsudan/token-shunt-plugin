#!/usr/bin/env python3
"""Offline sensitivity analysis. No model calls, file reads of source code or routing.

With no arguments, reproduce the historical comparisons. With --retained-tokens
and --requests, price an assumed *additional* context difference after the
measured umiushi task. Omit --cached-percent to span both cache extremes.
"""
import argparse
import csv
from decimal import Decimal
import json
from pathlib import Path
import re
from statistics import mean

HERE = Path(__file__).resolve().parent
# GPT-6.3 Astra Standard credits per million, 2026-12-20.
INPUT, CACHED, OUTPUT = 200, 10, 1000
MILLION = 1_000_000


def rows(name):
    with (HERE / name).open(encoding='utf-8', newline='') as source:
        return list(csv.DictReader(source))


def price(row, role):
    total, hits, output = (int(row[role + '_' + k]) for k in
                           ('input_tokens', 'cached_input_tokens', 'output_tokens'))
    if not 0 <= hits <= total or output < 0:
        raise ValueError('invalid token totals')
    return Decimal(INPUT * (total - hits) + CACHED * hits + OUTPUT * output) / MILLION


def measured_gaps():
    """All cross-arm differences are an observed range, not independent samples."""
    direct, delegated = [], []
    for r in rows('umiushi-codex-cost-2026-12-20.csv'):
        if r['arm'] not in ('fixed_direct', 'fixed_delegated'):
            continue
        if r['status'] != 'complete' or r['verified_use'] != 'True':
            raise ValueError('incomplete comparison')
        cost = price(r, 'parent') + price(r, 'reader')
        if cost != Decimal(r['credits']):
            raise ValueError('rate mismatch')
        (direct if r['arm'] == 'fixed_direct' else delegated).append(cost)
    if len(direct) != 2 or len(delegated) != 2:
        raise ValueError('expected two runs per arm')
    return (min(delegated) - max(direct), mean(delegated) - mean(direct),
            max(delegated) - min(direct))


def scenario(gaps, tokens, requests, cached=None):
    """Hold everything else equal, including the common prefix and output."""
    rates = [Decimal(CACHED), Decimal(INPUT)] if cached is None else [
        INPUT - Decimal(INPUT - CACHED) * cached / 100]
    low, _, high = gaps
    per_query = [tokens * rate / MILLION for rate in rates]
    lo = requests * min(per_query) - high
    hi = requests * max(per_query) - low
    verdict = 'direct_higher' if lo > 0 else 'direct_lower' if hi < 0 else 'uncertain'
    first = [int(gaps[1] // cost) + 1 if cost else None
             for cost in sorted(set(per_query), reverse=True)]
    return dict(direct_minus_delegated=[lo, hi], scenario_only=verdict,
                first_request_above_mean_gap=first)


def archive():
    # Select on pre-existing file sizes, never on the observed Read payload.
    catalog = HERE.parents[1] / 'evals/compare/cases.json'
    cases = json.loads(catalog.read_text(encoding='utf-8'))['cases']
    sizes = {c['id']: int(re.search(r'The file is (\d+) bytes', c['note'])[1])
             for c in cases if 'Dose point for reviews/django-dose-design' in c.get('note', '')}
    data = rows('django-dose-2026-09-17.csv')
    if len(data) != 80 or len(sizes) != 8 or set(sizes) != {r['case'] for r in data}:
        raise ValueError('unexpected Django comparison')

    def summarize(subset):
        diff = [Decimal(r['direct_cost_usd']) - Decimal(r['auto_cost_usd']) for r in subset]
        return dict(n=len(diff), direct_higher=sum(d > 0 for d in diff),
                    cheaper_auto_pass=sum(d > 0 and r['auto_pass'] == '1'
                                          for d, r in zip(diff, subset)),
                    savings_usd=sum(diff))
    cases_by_size = {name: dict(file_bytes=size, **summarize([r for r in data if r['case'] == name]))
                     for name, size in sorted(sizes.items(), key=lambda pair: pair[1])}
    thresholds = {b: summarize([r for r in data if sizes[r['case']] > b])
                  for b in [0, 16384, 32768, 65536]}
    # A retrospective diagnostic only. This feature is unavailable before the read.
    actual = summarize([r for r in data if int(r['direct_read_bytes']) >= 50000])
    turns = rows('multiturn-context-2026-09-18-turns.csv')
    groups = {}
    for r in turns:
        if r['completed'] != '1':
            raise ValueError('incomplete conversation')
        key = r['mode'], int(r['turn'])
        group = groups.setdefault(r['run'], {})
        if key in group:
            raise ValueError('duplicate turn')
        group[key] = Decimal(r['cost'])
    if len(groups) != 14 or any(len(g) != 10 for g in groups.values()):
        raise ValueError('missing conversation or turn')
    wins = [sum(sum(g['direct', t] - g['auto', t] for t in range(1, n + 1)) > 0
                for g in groups.values()) for n in range(1, 6)]
    return dict(cases=cases_by_size, file_bytes_above=thresholds,
                retrospective_read_bytes_ge_50000=actual,
                direct_higher_cumulative_by_turn=wins)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--retained-tokens', type=int, help='net extra tokens per later parent request')
    ap.add_argument('--requests', type=int, help='later parent requests carrying that difference')
    ap.add_argument('--cached-percent', type=int, help='cache share of the difference, 0..100')
    args = ap.parse_args()
    gaps = measured_gaps()
    result = dict(delegation_premium_credits=gaps)
    if any(v is not None for v in vars(args).values()):
        if args.retained_tokens is None or args.requests is None or min(args.retained_tokens, args.requests) < 0:
            ap.error('provide nonnegative --retained-tokens and --requests together')
        if args.cached_percent is not None and not 0 <= args.cached_percent <= 100:
            ap.error('--cached-percent must be 0..100')
        result['assumptions'] = vars(args)
        result.update(scenario(gaps, args.retained_tokens, args.requests, args.cached_percent))
    else:
        result['claude_archive'] = archive()
        result['example_10000_tokens_5_requests'] = {
            str(hit) if hit is not None else 'unknown': scenario(gaps, 10000, 5, hit)
            for hit in (100, 95, 90, 0, None)}
    print(json.dumps(result, indent=2, default=float))


if __name__ == '__main__':
    main()
