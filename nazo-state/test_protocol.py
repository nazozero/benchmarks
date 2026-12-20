import collections
import copy
import io
import unittest

from bench import freeze
from measure import metrics, resp, response_bytes
from report import decide, score
from suite import order, suite


class Protocol(unittest.TestCase):
    def test_balance(self):
        for n, rounds in [(3, 6), (4, 8), (6, 6), (5, 10)]:
            names = list('abcdef')[:n]
            orders = order(names, rounds, 1)
            self.assertEqual(orders, order(list(reversed(names)), rounds, 1))
            for col in zip(*orders):
                self.assertEqual(set(collections.Counter(col).values()), {rounds//n})
            pairs = collections.Counter((a,b) for row in orders for a,b in zip(row,row[1:]))
            self.assertEqual(len(pairs), n*(n-1))
            self.assertEqual(set(pairs.values()), {rounds//n})
        with self.assertRaises(ValueError):
            order(list('abcd'), 6, 0)

    def test_patterns(self):
        cases = suite('patterns')
        self.assertEqual(len(suite('compact')), 36)
        self.assertEqual(len({c['name'] for c in cases}), 7)
        self.assertEqual({c['pattern'] for c in cases}, {'S:S', 'Z:Z', 'G:G', 'R:R'})
        case = cases[-1]
        raw = {'configuration': dict(key_pattern='R:R', ratio='1:99', expiry_range='1:3'),
               'ALL STATS': {'Gets': {'Count': 99, 'Hits/sec': 80}, 'Sets': {'Count': 1},
                             'Totals': {'Count': 100, 'Ops/sec': 100, 'Misses/sec': 19,
                                        'Time-Serie': {'0': {'Bytes RX': 80*71+20*5}}}}}
        response_bytes(raw, case)
        raw['ALL STATS']['Totals']['Misses/sec'] = 18
        with self.assertRaises(ValueError):
            response_bytes(raw, case)
        self.assertEqual(score([dict(error='')], {}, case, 'ops_s'), 'descriptive_only')

    def test_tls_profiles(self):
        from types import SimpleNamespace
        from correctness.profiles import applicability, preset, validate
        for name in ('redis', 'valkey', 'kividb'):
            spec = preset(name)
            validate(spec)
            self.assertIsNone(applicability(SimpleNamespace(engine=name, profile=spec), 'tls.hybrid'))
        with self.assertRaises(ValueError):
            validate({'tls': {'args': ['{port}']}})
        for spec, status in [({}, 'UNVERIFIED'), ({'tls': False}, 'N/A')]:
            options = SimpleNamespace(engine='resp', profile=spec)
            self.assertEqual(applicability(options, 'tls.classic')[0], status)

    def test_specs(self):
        specs = suite('redis')
        self.assertEqual(len(specs), 3)
        self.assertEqual({s['seconds'] for s in specs}, {180})
        self.assertEqual({s['pipeline'] for s in specs}, {1, 10})
        for profile in ('core', 'collections', 'mutations', 'smoke'):
            cases = suite(profile)
            self.assertEqual(len(cases), len({c['name'] for c in cases}))

    def test_do_not_promote_noise(self):
        d = dict(one=[100]*6, two=[104]*6, AA=[101]*6)
        self.assertEqual(decide(d, 'one', 'ops_s'), 'unresolved')
        d['two'] = [150]*6
        self.assertEqual(decide(d, 'one', 'ops_s'), 'two')
        self.assertEqual(decide(d, 'one', 'cpu_us'), 'one')
        d['two'] = [90]*2+[150]*4
        self.assertEqual(decide(d, 'one', 'ops_s'), 'unresolved')
        d['AA'] = [120]*6
        self.assertEqual(decide(d, 'one', 'ops_s'), 'noisy')

    def test_gates(self):
        row = dict(error='', count=500000, p999_us=1, elapsed=30, wall=31, client_pct=45)
        case = dict(seconds=30, pipeline=16)
        self.assertEqual(score([row], dict(profile='core'), case, 'p999_us'), 'insufficient')
        self.assertEqual(score([row], dict(profile='smoke'), case, 'p999_us'), 'smoke')
        row['client_pct'] = 91
        self.assertEqual(score([row], dict(profile='core'), case, 'ops_s'), 'client_or_window')
        row['error'] = 'timeout'
        self.assertEqual(score([row], dict(profile='core'), case, 'ops_s'), 'failed')

    def test_resp(self):
        self.assertEqual(resp(io.BytesIO(b'*2\r\n:2\r\n$3\r\nabc\r\n')), [2, b'abc'])
        for bad in (b'$-1\r\n', b'-MISCONF\r\n', b'$5\r\nab'):
            with self.assertRaises(ValueError):
                resp(io.BytesIO(bad))

    def test_bad_receipts(self):
        raw = {'ALL STATS': {'Runtime': {'Unanswered requests': 0, 'Interrupted': 'false'},
               'Totals': {'Connection Errors': 0, 'Misses/sec': 0, 'Count': 10, 'Ops/sec': 5,
                          'Time-Serie': {'0': {'Count': 10, 'Bytes RX': 710}},
                          'Percentile Latencies': {'p50.00': .01, 'p99.00': .02, 'p99.90': .05}},
               'Gets': {'Count': 10}, 'Sets': {'Count': 0}}}
        self.assertEqual(metrics(raw)['p999_us'], 50)
        response_bytes(raw, suite('smoke')[0])
        for group, key in [('Totals', 'Errors'), ('Totals', 'Connection Errors'),
                           ('Totals', 'Retry Attempts'), ('Totals', 'Misses/sec'),
                           ('Runtime', 'Unanswered requests'), ('Totals', 'Count')]:
            broken = copy.deepcopy(raw)
            broken['ALL STATS'][group][key] = 1
            with self.assertRaises(ValueError):
                metrics(broken)
        raw['ALL STATS']['Totals']['Time-Serie']['0']['Bytes RX'] = 50
        with self.assertRaises(ValueError):
            response_bytes(raw, suite('smoke')[0])


if __name__ == '__main__':
    unittest.main()
