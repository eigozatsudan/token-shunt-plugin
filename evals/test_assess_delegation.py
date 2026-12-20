import io
from pathlib import Path
import runpy
import unittest

evaluate = runpy.run_path(str(Path(__file__).resolve().parents[1] /
                              'scripts/assess-delegation.py'))['evaluate']
HEADER = 'case,pair,arm,turn,cost,outcome\n'


def matched(n, case='A', outcomes=('correct', 'correct'), costs=(2, 1), turns=1):
    return ''.join(f'{case},{p},{arm},{t},{cost},{outcome}\n'
                   for p in range(n) for t in range(1, turns + 1)
                   for arm, cost, outcome in zip(('direct', 'delegated'), costs, outcomes))


def judge(rows, turns=1):
    return evaluate(io.StringIO(HEADER + rows), turns)['A']


class DelegationEvidence(unittest.TestCase):
    def test_pair_is_unit_and_cohorts_are_separate(self):
        self.assertEqual(judge(matched(2, turns=30), 30)['p_cost'], .25)
        self.assertEqual(judge(matched(6))['evidence'], ['cost'])
        self.assertEqual(judge(matched(6) + matched(6, 'B'))['evidence'], [])
        self.assertEqual(judge(matched(7) + matched(7, 'B'))['evidence'], ['cost'])

    def test_quality_at_premium_and_ties(self):
        result = judge(matched(8, outcomes=('unsupported', 'unknown_ok'), costs=(1, 3)))
        self.assertEqual(result['evidence'], ['unsupported_claims'])
        self.assertEqual(result['direct_minus_delegated_cost'], '-16')
        self.assertEqual(judge(matched(9, costs=(1, 1)))['decision'], 'no_recommendation')

    def test_no_new_errors_or_incomplete_pairs(self):
        for a, b in [('correct', 'abstained'), ('correct', 'wrong'),
                     ('unknown_ok', 'unsupported'), ('correct', 'failed')]:
            self.assertFalse(judge(matched(10, outcomes=(a, b)))['evidence'])
        self.assertFalse(judge(matched(10), 2)['evidence'])
        self.assertFalse(judge(matched(10) + 'A,11,direct,1,3,correct\n')['evidence'])

    def test_rare_large_loss_overrides_frequency(self):
        result = judge(matched(15) + 'A,16,direct,1,1,correct\nA,16,delegated,1,20,correct\n')
        self.assertLess(result['p_cost'], .025)
        self.assertFalse(result['evidence'])

    def test_first_crossover_is_not_a_final_win(self):
        rows = ('A,1,direct,1,1,correct\nA,1,delegated,1,2,correct\n'
                'A,1,direct,2,3,correct\nA,1,delegated,2,1,correct\n'
                'A,1,direct,3,1,correct\nA,1,delegated,3,3,correct\n')
        self.assertEqual(judge(rows)['first_crossover_turns'], [])
        result = judge(rows, 3)
        self.assertEqual(result['first_crossover_turns'], [2])
        self.assertEqual(result['cheaper_delegated'], 0)
        self.assertEqual(result['mean_cost'], {'direct': '5', 'delegated': '6'})

    def test_invalid_data_fails(self):
        for rows in ['', matched(1) * 2, matched(1, outcomes=('wrong', 'unsupported')),
                     matched(1, costs=(-1, 1)), matched(1, costs=(1, 'NaN')),
                     'A,1,bogus,1,1,correct\n', 'A,1,direct,1,1,other\n']:
            with self.assertRaises(ValueError):
                judge(rows)


if __name__ == '__main__':
    unittest.main()
