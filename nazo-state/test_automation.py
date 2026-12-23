from contextlib import contextmanager
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import attest
import auto
import bench
import dashboard
import distribution
import paired
import pilot
import replay
import publication
import report
import two_hour as timed
from suite import digest


def sample(output):
    names = ['Alder','Birch','Cedar','Drift','Ember','Fjord','Grove','Hazel']
    cfg,_ = auto.config({n:'redis' for n in names})
    cfg.update(server_cpus=list(range(12)),client_cpus=list(range(12,24)))
    cfg.update(timed.protocol(cfg))
    for name,engine in cfg['engines'].items():
        engine['sha256'] = hashlib.sha256(name.encode()).hexdigest()
    rows,summary,decisions,intervals = [],[],[],[]
    for j,c in enumerate(cfg['cases']):
        metrics = report.METRICS
        case = c['name']
        local = []
        for i,name in enumerate(names):
            speed = 1+(c['cores']-1)*(.38+.065*((i*3+j//2)%8))
            rate = (129000+8000*((i*7)%8))*speed/(1+(j%2)*2)
            values = dict(ops_s=rate,p99_us=[107,160,136,109,174,195,126,152][i]+j,p999_us=291+i*12+j,cpu_us=2+i*.8,
                          Pss=80+i*11,Pss_Anon=70+i*11,Pss_File=10)
            summary.append(dict(case=case,arm=name,**values))
            for k in range(1,cfg['rounds']+1):
                local.append(dict(case=case,arm=name,round=k,config='matched',busiest_pct=40+i,
                                  client_scale=1.02,**{m:v*(1+.013*((k*(i+1)+j)%7-3)) for m,v in values.items()}))
        for r in summary[-len(names):]:
            for m in metrics:
                from statistics import median
                r[m]=median(v[m] for v in local if v['arm']==r['arm'])
        rows.extend(local)
        rows.extend(dict(r,arm=label) for label,name in [('AA',names[0]),('AA2',names[1])]
                    for r in local if r['arm']==name)
        decisions.append(dict(case=case,**dict.fromkeys(metrics,'noisy' if j==13 else 'unresolved')))
        for m in metrics:
            intervals.extend(dict(case=case,**r) for r in paired.effects(local,names,m))
    snapshot=dict(memory={'MemTotal':64<<30,'SwapTotal':8<<30,'SwapUsed':0,'CommitLimit':40<<30},
                  counters={'pswpin':0,'pswpout':0},cgroup={'memory.max':64<<30},load=[0,0,0],pressure={})
    machine=dict(cpu='Synthetic CPU · DEMO',details=dict(os='Linux (demo)',smt='0',vm={'swappiness':60}),
                 kernel='demo',arch='x86_64',logical=24,allowed=24,physical=24,effective=24,
                 server=cfg['server_cpus'],client=cfg['client_cpus'],packages=1,quota=['max'],
                 ram=64<<30,limit=None,modules=[],storage=dict(filesystem='demo',bytes=512<<30,devices=[]),
                 before=snapshot,after=snapshot)
    return dashboard.build(cfg,summary,decisions,intervals,rows,output,'0'*64,True,machine)[0]


class Automation(unittest.TestCase):
    def test_dashboard(self):
        with tempfile.TemporaryDirectory() as tmp:
            rows = sample(Path(tmp))
            html = (Path(tmp)/'index.html').read_text()
            self.assertNotIn('@@DATA@@',html)
            self.assertNotIn('"advantage_ratio":',html)
            self.assertNotIn('SwapTotal',html)
            self.assertEqual(len(list(Path(tmp).glob('paired*.js'))),19)
            self.assertNotIn('cpu12-',next(Path(tmp).glob('paired0-*.js')).read_text())
            self.assertIn('SwapTotal',next(Path(tmp).glob('hardware-*.js')).read_text())
            self.assertIn('1:19',next(Path(tmp).glob('methods-*.js')).read_text())
            self.assertIn('SYNTHETIC',html)
            self.assertEqual(rows[0]['efficiency'],100)
            self.assertIsNone(rows[-1]['efficiency'])

    def test_probe(self):
        data = b'+PONG\r\n:0\r\n+OK\r\n$1\r\nv\r\n:1\r\n:1\r\n$1\r\nv\r\n:1\r\n$1\r\n1\r\n:1\r\n$1\r\nv\r\n*2\r\n$1\r\nv\r\n$1\r\nv\r\n+OK\r\n:119999\r\n'
        with patch('pilot.socket.create_connection') as conn:
            conn.return_value.__enter__.return_value.makefile.return_value = io.BytesIO(data)
            results = pilot.capabilities(1234)
        pilot.supported('full',{'service':results})
        results['ZSCORE'] = False
        pilot.supported('kv',{'service':results})
        with self.assertRaisesRegex(ValueError,'ZSCORE'):
            pilot.supported('full',{'service':results})

    def test_calibration(self):
        rows = [dict(rate=r,extra=.3,busy=b) for r,b in [(50,35),(92,60),(100,90)]]
        data = dict(trials={'a':rows,'b':rows})
        selection = pilot.choose(data,8,1000,7000)
        self.assertEqual(selection['clients'],64)
        self.assertEqual(selection['seconds'],5)
        with self.assertRaisesRegex(ValueError,'over budget'):
            pilot.choose(data,8,1900,6000)
        for row in rows:
            row['busy']=95
        self.assertFalse(pilot.choose(data,8,1000,7000)['headroom'])

    def test_scope_is_frozen(self):
        cfg,_=auto.config({f's{i}':'redis' for i in range(8)})
        names=cfg['engines']
        cap={k:True for k in [cmd[0] for cmd,_ in pilot.PROBES]+['SET EX']}
        cfg.update(server_cpus=list(range(16)), client_cpus=list(range(16,32)),requested_scope='auto',
                   pilot=dict(elapsed=100,capabilities={name:cap.copy() for name in names},
                              trials={name:[dict(rate=5,busy=10,extra=.8)]*3 for name in names}))
        self.assertEqual(timed.protocol(cfg)['scope'],'kv')
        for rows in cfg['pilot']['trials'].values():
            rows[0]['extra']=.1
        self.assertEqual(timed.protocol(cfg)['scope'],'full')
        cfg['pilot']['capabilities']['s0']['ZSCORE']=False
        self.assertEqual(timed.protocol(cfg)['scope'],'kv')
        cfg['requested_scope']='full'
        with self.assertRaisesRegex(ValueError,'ZSCORE'):
            timed.protocol(cfg)

    def test_distribution(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'binary'
            path.write_bytes(b'test')
            asset=dict(name='binary',digest='sha256:'+digest(path),browser_download_url='https://github.com/redis/redis/releases/download/fixture/binary')
            with patch('distribution.releases',return_value=[dict(tag_name='fixture',assets=[asset])]):
                self.assertTrue(distribution.identify('redis',path,digest(path),True))
                self.assertIsNone(distribution.identify('redis',path,'0'*64,True))
                self.assertIsNone(distribution.identify('redis',path,digest(path),False))

    def test_signed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            key=attest.keys(root)
            file=root/'plan.json'
            file.write_bytes(b'synthetic')
            with patch('attest.fetch',side_effect=OSError):
                self.assertEqual(attest.sign(file,key,True),'unavailable')
            attest.verify_local(file)
            file.write_bytes(b'changed')
            with self.assertRaises(ValueError):
                attest.verify_local(file)

    def test_no_manual_bypass(self):
        with self.assertRaisesRegex(ValueError,'automatic evidence'):
            bench.freeze(dict(profile='two-hour',automatic=False,review='x'))

    def test_automatic(self):
        self.campaign(True)
        with self.tsa() as (_,queries),patch('distribution.identify',return_value=None):
            self.campaign(False)
            self.assertEqual(len(queries),2)

    def campaign(self,offline):
        def fake_window(plan,engine,case,folder):
            if case is None:
                return {k:True for k in ['PING','DBSIZE','GET','SET']}
            d=case['seconds']
            for phase, duration in [('measure',d),('warmup',1)]:
                import evidence
                args=case['args'].copy() if phase=='measure' else evidence.reduced(case['args'])
                args[args.index('--test-time')+1]=str(duration)
                bench.write(folder/(phase+'.argv'),args)
                n=2000000*duration
                ratio=args[args.index('--ratio')+1]
                gets=n*int(ratio.split(':')[1])//sum(map(int,ratio.split(':')))
                bulk=case['size']+len(str(case['size']))+5
                totals={'Count':n,'Ops/sec':2000000,'Connection Errors':0,'Misses/sec':0,
                        'Percentile Latencies':{'p50':.1,'p99':.2,'p99.9':.3},
                        'Time-Serie':{'0':{'Count':n,'Bytes RX':bulk*gets+5*(n-gets)}}}
                bench.write(folder/(phase+'.json'),{'ALL STATS':{'Totals':totals,
                    'Runtime':{'Interrupted':'false','Unanswered requests':0},
                    'Gets':{'Count':gets},'Sets':{'Count':n-gets},'CPU':{'avg_cpu_utilization_pct':20}},
                    'configuration':{'ratio':ratio,'key_pattern':args[args.index('--key-pattern')+1]}})
            mem=dict(Pss=123,Pss_Anon=100,Pss_File=23)
            return dict(verified=case['keys'],completed=2000000*d,cpu_ns=1000000,
                samples=[[.3*d,mem],[.6*d,mem]],wall=d,config_before=evidence.EXPECTED,
                config_after=evidence.EXPECTED,hz=100,thread_samples=[[0,{'1':0}],[1500000000,{'1':75}]])
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/'results'
            cfg,_=auto.config({'one':'redis','two':'valkey'})
            cfg['client']=__file__
            for name,e in cfg['engines'].items():
                path=Path(tmp)/name
                path.write_text(name)
                e['argv'][0]=str(path)
            with patch('auto.config',return_value=(cfg,[])),patch('sys.argv',['auto.py',*(['--offline'] if offline else []),'--scope','kv','--run',str(root)]),patch('pilot.window',fake_window),patch('bench.window',fake_window),patch('bench.subprocess.check_output',return_value='mock'),patch('builtins.print'):
                auto.main()
                replay.verify(root,digest(root/'plan.json'),digest(root/'COMPLETE.json'))
            self.assertTrue((root/'report/index.html').is_file())
            plan=json.loads((root/'plan.json').read_bytes())
            self.assertNotIn('node',plan['host']['kernel'])
            self.assertIn('SwapUsed',json.loads((root/'raw/before.json').read_bytes())['memory'])
            self.assertTrue(json.loads((root/'verification.json').read_bytes())['recomputed'])
            self.assertFalse((root/'INCOMPLETE').exists())
            if not offline:
                self.assertTrue(publication.verify(root/'public')['publishable'])
                self.assertFalse((root/'public/plan.json').exists())
                self.assertTrue((root/'public/report/pareto.csv').is_file())
                (root/'public/COMPLETE.tsr').unlink()
                with self.assertRaises(ValueError):
                    publication.verify(root/'public')
                return
            self.assertFalse((root/'public').exists())
            self.assertFalse(json.loads((root/'verification.json').read_bytes())['publishable'])
            self.assertIn('Publication blocked',(root/'evidence.html').read_text())
            with self.assertRaisesRegex(ValueError,'timestamps'):
                replay.public_bundle(root)
            self.assertTrue((root/'report/pareto.csv').is_file())
            self.assertTrue((root/'report/coverage.csv').is_file())
            (root/'verification.json').write_text('{"result_timestamp":true}')
            with self.assertRaisesRegex(ValueError,'OpenSSL'):
                replay.verify(root,digest(root/'plan.json'),digest(root/'COMPLETE.json'))


    @contextmanager
    def tsa(self):
        # In-process HTTP substitute and disposable OpenSSL CA, no external requests.
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            cmd=attest.openssl
            ca=root/'test.pem'
            cert=root/'test.crt'
            cmd('req','-x509','-newkey','ec','-pkeyopt','ec_paramgen_curve:P-256','-nodes',
                '-subj','/CN=Fixture root','-keyout',root/'ca.key','-out',ca,
                '-addext','basicConstraints=critical,CA:TRUE')
            cmd('req','-new','-newkey','ec','-pkeyopt','ec_paramgen_curve:P-256','-nodes',
                '-keyout',root/'tsa.key','-subj','/CN=Fixture timestamp','-out',root/'req')
            (root/'ext').write_text('extendedKeyUsage=critical,timeStamping\nkeyUsage=critical,digitalSignature\n')
            cmd('x509','-req','-in',root/'req','-CA',ca,'-CAkey',root/'ca.key','-set_serial','2',
                '-extfile',root/'ext','-out',cert)
            (root/'serial').write_text('01\n')
            (root/'ts.cnf').write_text(f"""[tsa]
default_tsa = test
[test]
serial = {root}/serial
signer_cert = {cert}
signer_key = {root}/tsa.key
signer_digest = sha256
certs = {ca}
default_policy = 1.2.3.4.1
digests = sha256
""")
            queries=[]
            def fixture(path,query=None):
                if path!='tsr':
                    return (ca if path.endswith('.pem') else cert).read_bytes()
                queries.append(query)
                return cmd('ts','-reply','-config',root/'ts.cnf','-queryfile','/dev/stdin',data=query)
            pin=hashlib.sha256(cmd('x509','-in',ca,'-outform','DER')).hexdigest()
            with patch('attest.fetch',fixture),patch('attest.ROOT_PIN',pin):
                yield root,queries

    def test_rfc3161(self):
        with self.tsa() as (root,queries):
            file=root/'plan.json'
            file.write_bytes(b'SYNTHETIC - private local fixture')
            self.assertEqual(attest.sign(file,attest.keys(root),True),'verified')
            self.assertNotIn(file.read_bytes(),queries[0])
            self.assertIn(hashlib.sha256(file.read_bytes()).digest(),queries[0])
            self.assertGreater(attest.verify_time(file),0)
            file.write_bytes(b'altered')
            with self.assertRaises(ValueError):
                attest.verify_time(file)

    def test_correctness_proofs(self):
        import sys
        from correctness import __main__ as runner
        from correctness.compare import compare
        from correctness.gate import verify

        def mock_case(options,name,*args):
            row=dict(name=name,status='PASS',seconds=0.01,targets=['GET'],exercised=['GET'],
                     error='private reason')
            (options.out/name).mkdir()
            (options.out/name/'result.json').write_text(json.dumps(row))
            return row

        def run(path):
            cmd=['correctness','--profile',str(profile),'--label',path.name,
                 '--contract-only','--out',str(path),'--',sys.executable,'private-argv','{port}']
            with patch('sys.argv',cmd),patch.object(runner,'run_case',mock_case):
                self.assertEqual(runner.main(),0)

        with self.tsa() as (root,queries),patch('builtins.print'):
            profile=root/'secret.json'
            profile.write_text(json.dumps(dict(scenarios=dict(read=[dict(send=['GET','secret'],expect='value')]))))
            a,b=root/'one',root/'two'
            run(a)
            run(b)
            self.assertEqual(len(queries),4)
            verify(a,formal=True)
            combo=root/'comparison'
            compare([a,b],combo)
            self.assertTrue(publication.verify(combo/'public')['publishable'])
            self.assertEqual(len(queries),6)
            self.assertNotIn('private reason',(a/'public/report/index.html').read_text())
            self.assertNotIn('private-argv',(a/'public/report/index.html').read_text())
            self.assertFalse((a/'public/plan.json').exists())
            self.assertFalse((combo/'public/inputs/1/plan.json').exists())
            with patch('attest.fetch',side_effect=OSError):
                run(root/'unavailable')
            self.assertFalse((root/'unavailable/public').exists())
            http = attest.fetch
            def fail_completion(path,query=None):
                if path=='tsr' and (root/'partial/plan.tsr').exists():
                    raise OSError()
                return http(path,query)
            with patch('attest.fetch',fail_completion):
                run(root/'partial')
            self.assertTrue((root/'partial/plan.tsr').exists())
            self.assertFalse((root/'partial/public').exists())
            self.assertFalse(publication.read(root/'partial/verification.json')['publishable'])
            with self.assertRaisesRegex(ValueError,'missing timestamp'):
                publication.publish(root/'partial')
            with patch('attest.verify_time',side_effect=[200,100]),self.assertRaisesRegex(ValueError,'timestamp order'):
                publication.verify(a/'public')
            with patch('attest.ROOT_PIN','0'*64),self.assertRaisesRegex(ValueError,'unexpected TSA root'):
                publication.verify(a/'public')
            compare([a,root/'unavailable'],root/'blocked')
            self.assertFalse((root/'blocked/public').exists())
            for file in ['inputs/1/COMPLETE.tsr','inputs/2/plan.tsr','verification.json',
                         'report/cases.csv','evidence.html','signer.pem','tsa.pem','COMPLETE.json']:
                target=combo/'public'/file
                original=target.read_bytes()
                target.write_bytes(b'changed')
                with self.assertRaises((ValueError,OSError),msg=file):
                    publication.verify(combo/'public')
                target.write_bytes(original)
            (a/'public/plan.tsr').unlink()
            with self.assertRaises((ValueError,OSError)):
                compare([a,b],root/'changed')
            self.assertFalse((root/'changed/public').exists())
