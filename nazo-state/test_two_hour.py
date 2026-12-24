import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import auto
import replay
import bench
import two_hour as timed
from report import score
from suite import canonical


class ProtocolTests(unittest.TestCase):
    def plan(self, n=32):
        cfg, _ = auto.config({k:k for k in auto.COMMANDS})
        cfg.update(timed.resources({i:str(i) for i in range(n)}, {}))
        cfg.update(timed.protocol(cfg))
        return cfg

    def test_boundaries(self):
        for n, expected in [(2,[1]), (3,[1]), (4,[1,2]), (7,[1,3]), (8,[1,4]),
                            (12,[1,4,6]), (15,[1,4,7]), (16,[1,4,8]), (17,[1,4,8]),
                            (18,[1,4,8,9]), (64,[1,4,8,32])]:
            plan = self.plan(n)
            self.assertEqual(sorted({c['cores'] for c in plan['cases']}), expected)
            self.assertGreaterEqual(len(plan['client_cpus']), max(expected))
            self.assertLessEqual(plan['budget']['timed_seconds'], 5890)
            for c in plan['cases']:
                self.assertLessEqual(c['threads'], len(plan['client_cpus']))
                self.assertEqual(int(c['args'][3])*c['threads'], 1 if '-c1-' in c['name'] else 64)

    def test_smt_quota(self):
        topo = {i:str(i//2) for i in range(289,297)}
        self.assertEqual(timed.resources(topo, {'a':'max 100', 'b':'450 100'}),
                         dict(server_cpus=[289,290], client_cpus=[292,294]))
        with self.assertRaises(ValueError):
            timed.resources(topo, {'a':'199 100'})

    def test_numa_pairs_and_quota(self):
        topology = {i:i for i in range(10)}
        nodes = {i:i//5 for i in topology}
        self.assertEqual(timed.resources(topology,{'group':'500 100'},nodes),
                         dict(server_cpus=[0,5],client_cpus=[1,6,2]))
        layout = timed.resources(topology,{},nodes)
        self.assertEqual(len(layout['server_cpus']),5)
        self.assertEqual(set(layout['client_cpus']+layout['server_cpus']),set(topology))

    def test_per_connection_ratio_bounds(self):
        from measure import response_bytes
        for case in self.plan()['cases']:
            if case['family']!='kv':
                continue
            args = case['args']
            ratio = args[args.index('--ratio')+1]
            a,b = map(int,ratio.split(':'))
            cfg = dict(ratio=ratio,key_pattern=case.get('pattern','R:R'),expiry_range='120:180')
            count = 100000
            def check(sets):
                gets = count-sets
                size = case['size']+len(str(case['size']))+5
                response_bytes({'configuration':cfg,'ALL STATS':dict(Gets=dict(Count=gets),
                    Sets=dict(Count=sets),Totals={'Count':count,
                    'Time-Serie':{'0':{'Bytes RX':size*gets+5*sets}}})},case)
            check(count*a//(a+b))
            with self.assertRaisesRegex(ValueError,'actual SET:GET'):
                check(0 if a else count)
            if a and b:
                check(count*a//(a+b)+1)
                with self.assertRaisesRegex(ValueError,'actual SET:GET'):
                    check(count*a//(a+b)+100)

    def test_wall_clock_bounds(self):
        import audit
        row = dict(started_ns=0,ended_ns=3100000000)
        audit.check_elapsed(row,dict(seconds=2))
        with self.assertRaisesRegex(ValueError,'shorter'):
            audit.check_elapsed(row,dict(seconds=3))

    def test_early_worker_and_runtime(self):
        import evidence
        samples = [[0,{'main':0,'worker':0}],[1000000000,{'main':1,'worker':100}],
                   [1500000000,{'main':1}]]
        self.assertEqual(evidence.busiest(samples,100),100)
        self.assertEqual(evidence.busiest([[0,{'x':0}],[10**9,{'x':100}],[2*10**9,{'x':100}]],100),100)
        samples[0][1].pop('worker')
        self.assertIsNone(evidence.busiest(samples,100))
        cfg = evidence.EXPECTED
        for start,end in [({'evicted_keys':'0'},{'evicted_keys':'1'}), ({},{'aof_enabled':'1'})]:
            self.assertEqual(evidence.equivalence(cfg,cfg,start,end),'mismatch')
        info=dict(aof_enabled='0',maxmemory='0',maxmemory_policy='noeviction')
        self.assertEqual(evidence.equivalence({}, {}, info, info),'unknown')
        self.assertEqual(evidence.equivalence({'save':''},{'save':''},info,info),'matched')

    def test_balance(self):
        plan = self.plan()
        windows = list(bench.windows(plan))
        self.assertEqual(len(windows), 1900)
        for schedule in plan['schedule'].values():
            for col in zip(*schedule):
                self.assertEqual(set(col), set(timed.arms(plan)))
            self.assertEqual(len({pair for row in schedule for pair in zip(row,row[1:])}),90)
        for _, _, engine, meta in windows:
            self.assertEqual(engine, {'AA':plan['control'],'AA2':plan['control2']}.get(meta['arm'],meta['arm']))

    def test_binding(self):
        cfg, _ = auto.config({k:k for k in auto.COMMANDS})
        with tempfile.TemporaryDirectory() as tmp, patch('bench.subprocess.check_output',return_value='mock'):
            for i, engine in enumerate(cfg['engines'].values()):
                path = Path(tmp)/str(i)
                path.write_text(str(i))
                engine['argv'][0] = str(path)
            cfg['client'] = __file__
            plan = json.loads(canonical(bench.freeze(cfg)))
            timed.validate(plan)
            plan['client_cpus'].append(8888)
            with self.assertRaises(ValueError):
                timed.validate(plan)

    def test_controls(self):
        plan = self.plan()
        rows = [dict(arm=name,error='',config='matched',busiest_pct=25,client_scale=1,client_pct=20,wall=2,elapsed=2,count=20000,ops_s=10)
                for name in timed.arms(plan) for _ in range(10)]
        def result():
            return score(rows, plan, plan['cases'][0], 'ops_s')
        self.assertEqual(result(), 'unpaired')
        for k in ('client_pct','busiest_pct'):
            rows[0][k]=95
            self.assertEqual(result(),'unpaired')
            rows[0][k]=95.01
            self.assertEqual(result(),'client_or_window')
            rows[0][k]=20
        for name in ('AA','AA2'):
            for r in rows:
                r['ops_s'] = 20 if r['arm'] == name else 10
            self.assertEqual(result(), 'noisy')

    def test_deadline(self):
        with self.assertRaises(timed.Deadline), timed.deadline(.02):
            try:
                time.sleep(.5)
            except Exception:
                self.fail('window handler swallowed deadline')

    def test_mock_campaign(self):
        import report
        from suite import digest
        cfg, _ = auto.config({k:k for k in auto.COMMANDS})
        seen = []

        def fake_window(plan, engine, case, folder):
            seen.append((len(plan['server_cpus']), case['cores']))
            return {}

        def fake_extract(folder, meta, case, engine):
            row = json.loads((folder/'receipt.json').read_bytes())
            self.assertTrue(all(row[k] == v for k,v in meta.items()))
            return dict(meta, error='',config='matched',busiest_pct=25,client_scale=1, client_pct=20, wall=2, elapsed=2, count=2000000,
                        **dict.fromkeys(report.METRICS, 10))

        with tempfile.TemporaryDirectory() as tmp, patch('bench.subprocess.check_output',return_value='mock'), \
                patch('bench.window',fake_window), patch('report.extract',fake_extract), patch('builtins.print'):
            root = Path(tmp)
            for i, engine in enumerate(cfg['engines'].values()):
                path = root/str(i)
                path.write_text(str(i))
                engine['argv'][0] = str(path)
            cfg['client'] = __file__
            plan = bench.freeze(cfg)
            file = root/'plan.json'
            bench.write(file, plan)
            bench.run(file, digest(file), root/'raw')
            report.report(root/'raw',digest(file),root/'report')
            self.assertEqual(len(seen),plan['budget']['windows'])
            self.assertTrue(all(a == b for a,b in seen))
            self.assertIn('unpaired',(root/'report/decisions.csv').read_text())
            replay.snapshot(root, plan)
            replay.seal(root, digest(file))
            completion = digest(root/'COMPLETE.json')
            with self.assertRaisesRegex(ValueError,'unsigned'):
                replay.verify(root, digest(file), completion)
            (root/'report/summary.csv').write_text('altered')
            with self.assertRaisesRegex(ValueError, 'published tables changed'):
                replay.verify(root, digest(file), completion)
            with patch('bench.window',side_effect=timed.Deadline), self.assertRaises(timed.Deadline):
                bench.run(file,digest(file),root/'partial')
            self.assertFalse((root/'partial/SHA256.json').exists())

    def test_evidence_gates(self):
        import evidence
        plan = self.plan()
        self.assertEqual(evidence.config_status(evidence.EXPECTED, {}), 'unknown')
        self.assertEqual(evidence.config_status(evidence.EXPECTED, {'save':'60 1'}), 'mismatch')
        self.assertEqual(evidence.config_status(evidence.EXPECTED, evidence.EXPECTED), 'matched')
        samples = [[0,{'1':0,'2':4}],[1500000000,{'1':15,'2':139}]]
        self.assertAlmostEqual(evidence.busiest(samples,100),90)
        self.assertIsNone(evidence.busiest(samples[:1],100))
        for field,value,reason in [('config','unknown','config_unverified'),
                                   ('busiest_pct',96,'client_or_window'),
                                   ('client_scale',1.2,'client_scaling')]:
            rows = [dict(arm=name,error='',config='matched',busiest_pct=25,client_scale=1,
                         client_pct=20,wall=2,elapsed=2,count=20000,ops_s=10)
                    for name in timed.arms(plan) for _ in range(10)]
            for row in rows[:10]:
                row[field] = value
            self.assertEqual(score(rows,plan,plan['cases'][0],'ops_s'),reason)

    def test_paired(self):
        import paired
        names = list('abcdefgh')
        rows = [dict(arm=n,round=i,ops_s=110 if n == 'a' else 100) for n in names for i in range(1,11)]
        effects = list(paired.effects(rows[::-1],names,'ops_s'))
        self.assertEqual(len(effects),28)
        self.assertAlmostEqual(effects[0]['lower'],1.1)
        self.assertAlmostEqual(effects[0]['upper'],1.1)
        self.assertGreaterEqual(effects[0]['coverage'],.95)
        self.assertEqual(paired.winner(rows,names,'ops_s'),'a')
        rows[0]['ops_s'] = 99
        self.assertEqual(paired.winner(rows,names,'ops_s'),'unresolved')
        for row in rows:
            row['cpu_us'] = 1 if row['arm']=='b' else 2
        self.assertEqual(paired.winner(rows,names,'cpu_us'),'b')

    def test_workloads(self):
        import evidence
        cases = self.plan()['cases']
        self.assertEqual({'kv','zset','list','counter','batch','hash'}, {c['family'] for c in cases})
        self.assertEqual({'1:19','1:4','1:0'}, {c['ratio'] for c in cases if 'ratio' in c})
        for case in cases:
            warm = evidence.reduced(case['args'])
            self.assertEqual(int(warm[1])*int(warm[3]),int(case['args'][1])*int(case['args'][3]))
            self.assertEqual(warm[4:],case['args'][4:])

    def test_extract_evidence(self):
        import evidence
        import report
        case = self.plan()['cases'][0]
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for phase, duration in [('warmup',1),('measure',2)]:
                args = case['args'].copy()
                args[args.index('--test-time')+1] = str(duration)
                bench.write(folder/(phase+'.argv'),args)
                n = 100*duration
                totals = {'Count':n,'Ops/sec':100,'Connection Errors':0,'Misses/sec':0,
                          'Percentile Latencies':{'p50':.1,'p99':.2,'p99.9':.3},
                          'Time-Serie':{'0':{'Count':n,'Bytes RX':71*n}}}
                bench.write(folder/(phase+'.json'),{'ALL STATS':{'Totals':totals,
                    'Runtime':{'Interrupted':'false','Unanswered requests':0},
                    'Gets':{'Count':n},'Sets':{'Count':0},'CPU':{'avg_cpu_utilization_pct':20}},
                    'configuration':dict(ratio='0:1',key_pattern='R:R')})
            bench.write(folder/'receipt.json',dict(started_ns=0,ended_ns=3100000000,verified=case['keys'],completed=200,cpu_ns=100,
                samples=[[.3,{'Pss':1}],[.6,{'Pss':2}]],wall=2,config_before=evidence.EXPECTED,
                runtime_before={'threads':1},runtime_after={'threads':1},
                config_after=evidence.EXPECTED,hz=100,thread_samples=[[0,{'1':0}],[1500000000,{'1':75}]]))
            result = report.extract(folder,{},case,{'sha256':'mock'})
            self.assertEqual((result['config'],result['busiest_pct'],result['server_threads']),('matched',50,1))
            (folder/'warmup.argv').write_text('[]')
            with self.assertRaisesRegex(ValueError,'client parameters'):
                report.extract(folder,{},case,{'sha256':'mock'})

    def test_config_probe(self):
        import evidence
        import io
        data = b'*2\r\n$10\r\nappendonly\r\n$2\r\nno\r\n*2\r\n$4\r\nsave\r\n$0\r\n\r\n-ERR denied\r\n*0\r\n'
        with patch('evidence.socket.create_connection') as connect:
            client = connect.return_value.__enter__.return_value
            client.makefile.return_value = io.BytesIO(data)
            result = evidence.settings(1234)
            self.assertEqual(result,dict(appendonly='no',save='',maxmemory=None,
                                        **{'maxmemory-policy':None}))
            self.assertNotIn(b'*\r\n',client.sendall.call_args.args[0])

    def test_linux_thread_snapshot(self):
        import evidence
        import os
        _, ticks = evidence.snapshot(os.getpid())
        self.assertIn(str(os.getpid()), ticks)

    def test_distribution_sources(self):
        engine = dict(version='1', sha256='a'*64)
        plan = dict(engines={'db':engine})
        with self.assertRaisesRegex(ValueError, 'missing distribution'):
            timed.check_origins(plan)
        engine.update(project='redis',origin=dict(kind='official_binary',version='1',
                      artifact='bin',asset_digest='sha256:'+'a'*64,sha256='a'*64,
                      url='https://example.invalid/bin'))
        with self.assertRaisesRegex(ValueError,'unexpected release'):
            timed.check_origins(plan)
        engine['origin']['url']='https://github.com/redis/redis/releases/download/1/bin'
        timed.check_origins(plan)
        engine['origin']['sha256']='b'*64
        with self.assertRaisesRegex(ValueError,'digest mismatch'):
            timed.check_origins(plan)

    def test_arbitrary_services(self):
        import paired
        for size in range(1,10):
            services = {f's{i}':['custom-server','--port','{port}'] for i in range(size)}
            cfg, _ = auto.config(services)
            cfg.update(server_cpus=[0,1],client_cpus=[2,3],scope='kv')
            cfg.update(timed.protocol(cfg))
            labels = timed.arms(cfg)
            self.assertEqual(len(labels)%2,0)
            self.assertEqual(cfg['rounds']%len(labels),0)
            self.assertGreaterEqual(cfg['rounds'],10)
            self.assertTrue(all(c['family']=='kv' and 'ttl' not in c for c in cfg['cases']))
            windows = list(bench.windows(cfg))
            self.assertEqual(len(windows),cfg['budget']['windows'])
            self.assertEqual({w[2] for w in windows},set(services))
            for col in zip(*next(iter(cfg['schedule'].values()))):
                self.assertEqual(set(col),set(labels))
            rows = [dict(arm=n,round=i,ops_s=1) for n in services for i in range(1,cfg['rounds']+1)]
            effects = list(paired.effects(rows,services,'ops_s'))
            self.assertEqual(len(effects),size*(size-1)//2)
            self.assertTrue(all(e['coverage']>=.95 and e['paired_rounds']==cfg['rounds'] for e in effects))

    def test_discovery_and_budget(self):
        with patch('auto.shutil.which',side_effect=lambda n: '/bin/'+n if n=='keydb-server' else None):
            cfg, missing = auto.config()
        self.assertEqual(list(cfg['engines']),['keydb'])
        self.assertEqual(missing,['memtier_benchmark'])
        with self.assertRaises(ValueError):
            auto.config({'other':['server','1234']})
        cfg,_ = auto.config({f's{i}':'redis' for i in range(10)})
        cfg.update(server_cpus=list(range(16)),client_cpus=list(range(16,32)))
        with self.assertRaisesRegex(ValueError,'exceeds two hours'):
            timed.protocol(cfg)
        cfg.update(scope='kv')
        self.assertEqual(timed.protocol(cfg)['rounds'],12)
