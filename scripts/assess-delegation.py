#!/usr/bin/env python3
"""Compare matched, scored conversations offline. This command never changes routing."""
import argparse
import csv
import json
from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation
from fractions import Fraction

ARMS = ('direct', 'delegated')
OUTCOMES = {'correct', 'wrong', 'abstained', 'unknown_ok', 'unsupported', 'failed'}
FIELDS = ('case', 'pair', 'arm', 'turn', 'cost', 'outcome')


def sign_test(diffs):
    """One-sided exact sign test for positive direct-minus-delegated differences."""
    wins = sum(x > 0 for x in diffs)
    losses = sum(x < 0 for x in diffs)
    n = wins + losses
    term = total = 1
    for k in range(1, losses + 1):
        term = term * (n - k + 1) // k
        total += term
    return Fraction(total, 2 ** n)


def load(source):
    reader = csv.DictReader(source)
    names = reader.fieldnames or []
    if not set(FIELDS).issubset(names) or len(set(names)) != len(names):
        raise ValueError('expected unique columns including ' + ', '.join(FIELDS))
    groups = defaultdict(lambda: defaultdict(dict))
    for row in reader:
        try:
            case, pair, arm, turn, cost, outcome = (row[k].strip() for k in FIELDS)
            turn, cost = int(turn), Decimal(cost)
            if (not case or not pair or arm not in ARMS or turn < 1 or not cost.is_finite()
                    or cost < 0 or outcome not in OUTCOMES or None in row):
                raise ValueError
        except (AttributeError, InvalidOperation, ValueError) as exc:
            raise ValueError('invalid row at line %d' % reader.line_num) from exc
        records = groups[case][pair]
        if (arm, turn) in records:
            raise ValueError('duplicate observation at line %d' % reader.line_num)
        records[arm, turn] = cost, outcome
    if not groups:
        raise ValueError('no observations')
    return groups


def assess(pairs, turns, threshold):
    costs, unsupported = [], []
    regressions = set()
    incomplete = 0
    unknown_questions = 0
    totals = dict.fromkeys(ARMS, Decimal(0))
    outcomes = {arm: Counter() for arm in ARMS}
    reversals = []
    for records in pairs.values():
        if any((a, t) not in records or records[a, t][1] == 'failed'
               for a in ARMS for t in range(1, turns + 1)):
            incomplete += 1
            continue
        gap, fewer = Decimal(0), 0
        started_cheaper = False
        reversal = None
        for turn in range(1, turns + 1):
            (x, a), (y, b) = (records[arm, turn] for arm in ARMS)
            gap += x - y
            totals['direct'] += x
            totals['delegated'] += y
            outcomes['direct'][a] += 1
            outcomes['delegated'][b] += 1
            if turn == 1:
                started_cheaper = gap < 0
            elif started_cheaper and gap > 0 and reversal is None:
                reversal = turn
            unknown = ('unknown_ok', 'unsupported')
            if (a in unknown) != (b in unknown):
                raise ValueError('both arms must use the same answerability label')
            unknown_questions += a in unknown
            fewer += (a == 'unsupported') - (b == 'unsupported')
            if b in ('wrong', 'abstained', 'unsupported') and b != a:
                regressions.add(b)
        costs.append(gap)
        unsupported.append(fewer)
        if reversal is not None:
            reversals.append(reversal)
    pc, ph = sign_test(costs), sign_test(unsupported)
    evidence = []
    if not incomplete and not regressions:
        if sum(costs) > 0 and pc <= threshold:
            evidence.append('cost')
        if sum(unsupported) > 0 and ph <= threshold:
            evidence.append('unsupported_claims')
    return dict(decision='consider_delegation' if evidence else 'no_recommendation',
                evidence=evidence, complete_pairs=len(costs), incomplete_pairs=incomplete,
                new_errors=sorted(regressions), turns=turns,
                mean_cost={a: str(totals[a] / len(costs)) if costs else None for a in ARMS},
                first_crossover_turns=sorted(reversals), outcomes=outcomes,
                direct_minus_delegated_cost=str(sum(costs)), cheaper_delegated=sum(x > 0 for x in costs),
                unanswerable_per_arm=unknown_questions, fewer_unsupported=sum(unsupported),
                p_cost=float(pc), p_unsupported=float(ph), threshold=float(threshold))


def evaluate(source, turns):
    if turns < 1:
        raise ValueError('turns must be positive')
    groups = load(source)
    # Two endpoints for each pre-specified case. A whole conversation is one observation.
    threshold = Fraction(1, 20 * 2 * len(groups))
    return {case: assess(pairs, turns, threshold) for case, pairs in groups.items()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('csv')
    parser.add_argument('--turns', type=int, required=True, help='preselected conversation length')
    args = parser.parse_args()
    try:
        with open(args.csv, newline='', encoding='utf-8') as source:
            print(json.dumps(evaluate(source, args.turns), indent=2, ensure_ascii=False))
    except (OSError, ValueError, csv.Error) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    main()
