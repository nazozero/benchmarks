import unittest
from collections import Counter

from acceptance.accept import rows_for
from bench import freeze, windows
from budget import budget
from suite import order, suite


class CompactTests(unittest.TestCase):
    def test_embedded_pairing(self):
        rows = rows_for('compact')
        self.assertEqual(rows, rows_for('compact'))
        self.assertEqual(len(rows), 200)
        self.assertEqual({r['engine'] for r in rows}, {'nazo', 'kevy'})
        groups = Counter((r['seed'], r['work'], r['workers'], r['payload'], r['pass_name'])
                         for r in rows)
        self.assertEqual(set(groups.values()), {2})
        self.assertTrue(all(r['durability'] == 'memory' for r in rows))

    def test_tcp_windows(self):
        cases = suite('compact')
        self.assertEqual(len({c['name'] for c in cases}), 12)
        for case in cases:
            args = case['args']
            self.assertEqual(int(args[args.index('--test-time')+1]), case['seconds'])
            self.assertLessEqual(case['keys'] * case['size'], 64 << 20)
        arms = ['A', 'B', 'C', 'D', 'E', 'AA']
        plan = dict(cases=cases, control='A',
                    schedule={c['name']: order(arms, 6, c['name']) for c in cases})
        rows = list(windows(plan))
        self.assertEqual(Counter(m['arm'] for _, _, _, m in rows), dict.fromkeys(arms, 72))
        self.assertEqual(sum(a == 'A' for _, _, a, _ in rows), 144)

    def test_memory_only(self):
        with self.assertRaisesRegex(Exception, 'compact requires memory'):
            freeze(dict(profile='compact', contract='always'))

    def test_budget(self):
        self.assertEqual(budget(5)['all_serial_s'], 5088)
        self.assertEqual(budget(3)['tcp_rounds'], 8)
        self.assertEqual(budget(4)['tcp_rounds'], 10)
        with self.assertRaises(ValueError):
            budget(4, 6)
        with self.assertRaises(ValueError):
            budget(5, repetitions=3)
