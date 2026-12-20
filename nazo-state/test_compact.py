import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from collections import Counter

from acceptance.accept import rows_for
from acceptance.verify import audit
from measure import records, response_bytes, window
from report import score
from bench import configure_features, freeze, windows
from budget import budget
from suite import order, suite


class CompactTests(unittest.TestCase):
    def test_embedded_pairing(self):
        rows = rows_for('compact')
        self.assertEqual(rows, rows_for('compact'))
        self.assertEqual(len(rows), 720)
        self.assertEqual({r['engine'] for r in rows}, {'nazo', 'kevy'})
        groups = Counter((r['seed'], r['work'], r['workers'], r['payload'], r['keys'], r['pass_name'])
                         for r in rows)
        self.assertEqual(set(groups.values()), {2})
        self.assertEqual(len(groups), 36 * 2 * 5)
        for a, b in zip(rows[::2], rows[1::2]):
            self.assertNotEqual(a['engine'], b['engine'])
            self.assertEqual({k: v for k, v in a.items() if k not in ('engine', 'id')},
                             {k: v for k, v in b.items() if k not in ('engine', 'id')})
        self.assertTrue(all(r['durability'] == 'memory' for r in rows))

    def test_tcp_windows(self):
        cases = suite('compact')
        self.assertEqual(len({c['name'] for c in cases}), 36)
        for case in cases:
            args = case['args']
            self.assertEqual(int(args[args.index('--test-time')+1]), case['seconds'])
            self.assertLessEqual(case['keys'] * case['size'], 64 << 20)
        arms = ['A', 'B', 'C', 'D', 'E', 'AA']
        plan = dict(cases=cases, control='A',
                    schedule={c['name']: order(arms, 6, c['name']) for c in cases})
        rows = list(windows(plan))
        self.assertEqual(Counter(m['arm'] for _, _, _, m in rows), dict.fromkeys(arms, 216))
        self.assertEqual(sum(a == 'A' for _, _, a, _ in rows), 432)

    def test_full_defaults(self):
        from correctness.features import BUNDLES
        with tempfile.TemporaryDirectory() as tmp:
            for name, names in BUNDLES.items():
                engine = dict(argv=[str(Path(tmp) / (name + '-server'))], module_dir=tmp)
                with self.assertRaises(ValueError):
                    configure_features('Other', engine, False)
                for filename in names:
                    (Path(tmp) / filename).write_bytes(b'fixture')
                configure_features('Other', engine, False)
                self.assertEqual(engine['feature_scope'], 'full-without-lua')
                self.assertEqual(engine['argv'].count('--loadmodule'), len(names))
                self.assertEqual(len(engine['module_hashes']), len(names))
                self.assertIn('FT.CREATE', engine['required_commands'])
                self.assertEqual('TS.CREATE' in engine['required_commands'], name == 'redis')

    def test_memory_only(self):
        with self.assertRaisesRegex(Exception, 'compact requires memory'):
            freeze(dict(profile='compact', contract='always'))

    def test_budget(self):
        self.assertEqual(budget(5)['all_serial_s'], 5457.6)
        self.assertEqual(budget(3)['tcp_rounds'], 8)
        self.assertEqual(budget(4)['tcp_rounds'], 10)
        with self.assertRaises(ValueError):
            budget(4, 6)
        with self.assertRaises(ValueError):
            budget(5, repetitions=3)

    def test_reject_missing_pair(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'plan.json'
            path.write_text(json.dumps(dict(schema='acceptance-plan-v1', suite='compact',
                                            repetitions=5, rows=rows_for('compact')[:-2])))
            with self.assertRaisesRegex(ValueError, 'incomplete'):
                audit(path)

    def test_command_shapes(self):
        cases = suite('compact')
        self.assertEqual(len({tuple(c['args']) + (c.get('fields'),) for c in cases}), 36)
        for c in cases:
            if c['family'] == 'field':
                loaded = list(records(c, True))
                checked = list(records(c, False))
                self.assertEqual(len(loaded), c['fields'] * c['keys'])
                self.assertEqual(len(checked), len(loaded) + c['keys'])
                self.assertEqual(checked[0], (['HLEN', 'memtier-1'], c['fields']))
            if c['family'] == 'nx':
                self.assertEqual(next(records(c, False))[1], b'z' * c['size'])
                length = 5
            elif c['family'] == 'batch':
                width = c['width']
                length = len(f'*{width}\r\n') + width * len(b'$64\r\n' + b'x'*64 + b'\r\n')
            else:
                continue
            sample = {'Bytes RX': length}
            raw = {'ALL STATS': {'Totals': {'Count': 1, 'Time-Serie': {'0': sample}}}}
            response_bytes(raw, c)
            sample['Bytes RX'] -= 1
            with self.assertRaises(ValueError):
                response_bytes(raw, c)

    def test_no_tail_ranking_with_too_few_batches(self):
        row = dict(error='', client_pct=2, wall=2, elapsed=2, count=99999, p999_us=10)
        self.assertEqual(score([row], dict(profile='compact'), suite('compact')[0],
                               'p999_us'), 'insufficient')

    @unittest.skipUnless(shutil.which('redis-server') and shutil.which('memtier_benchmark'),
                         'requires local Redis and memtier')
    def test_new_commands_on_redis(self):
        cpus = sorted(os.sched_getaffinity(0))
        if len(cpus) < 2:
            self.skipTest('requires two CPUs')
        cfg = json.loads(Path(__file__).with_name('smoke.json').read_text())
        cfg.update(client_cpus=cpus[:1], server_cpus=cpus[1:2], client=shutil.which('memtier_benchmark'))
        cfg['engines']['Redis']['argv'][0] = shutil.which('redis-server')
        # Exercise the actual command path under smoke rules, without scoring.
        from suite import digest
        server = cfg['engines']['Redis']
        server['sha256'] = digest(server['argv'][0])
        cfg.update(warmup=1, settle=.1)
        for case in suite('compact'):
            if case['family'] in ('nx', 'batch', 'field'):
                with self.subTest(case=case['name']), tempfile.TemporaryDirectory() as d:
                    receipt = window(cfg, server, case, Path(d))
                    self.assertEqual(receipt['verified'], case['keys'])
