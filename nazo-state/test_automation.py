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
        results.update(overwrite=True,increment=True,ordered_mget=True)
        pilot.supported('full',{'service':results})
        results['ZSCORE'] = False
        pilot.supported('kv',{'service':results})
        with self.assertRaisesRegex(ValueError,'ZSCORE'):
            pilot.supported('full',{'service':results})

    def test_contract_probes(self):
        from correctness.wire import Simple
        answers = [Simple(b'OK'),Simple(b'OK'),b'old',Simple(b'OK'),b'other',bytes(range(256)),None,
                   2,b'2',[b'other',None,bytes(range(256))]]
        with patch('pilot.socket.create_connection'),patch('pilot.read',side_effect=answers):
            self.assertTrue(all(pilot.semantics(1).values()))
        answers[5] = b'old'
        with patch('pilot.socket.create_connection'),patch('pilot.read',side_effect=answers):
            self.assertFalse(pilot.semantics(1)['overwrite'])

    def test_calibration(self):
        rows = [dict(rate=r,extra=.3,busy=b) for r,b in [(50,35),(92,60),(100,90)]]
        data = dict(trials={'a':rows,'b':rows})
        selection = pilot.choose(data,8,1000,7000)
        self.assertEqual(selection['clients'],128)
        self.assertEqual(selection['seconds'],5)
        with self.assertRaisesRegex(ValueError,'over budget'):
            pilot.choose(data,8,1900,6000)
        for row in rows:
            row['busy']=95
        self.assertTrue(pilot.choose(data,8,1000,7000)['headroom'])
        rows[-1]['busy']=95.01
        self.assertEqual(pilot.choose(data,8,1000,7000)['clients'],64)
        for row in rows:
            row['busy']=95.01
        self.assertFalse(pilot.choose(data,8,1000,7000)['headroom'])

    def test_scope_is_frozen(self):
        cfg,_=auto.config({f's{i}':'redis' for i in range(8)})
        names=cfg['engines']
        cap={k:True for k in [cmd[0] for cmd,_ in pilot.PROBES]+['SET EX','overwrite','increment','ordered_mget']}
        cfg.update(server_cpus=list(range(16)), client_cpus=list(range(16,32)),requested_scope='auto',
                   pilot=dict(elapsed=100,capabilities={name:cap.copy() for name in names},
                              trials={name:[dict(rate=5,busy=10,extra=.8)]*3 for name in names}))
        self.assertEqual(timed.protocol(cfg)['scope'],'kv')
        for rows in cfg['pilot']['trials'].values():
            rows[0]['extra']=.1
        self.assertEqual(timed.protocol(cfg)['scope'],'full')
        for missing in ('ZSCORE','increment','ordered_mget'):
            with self.subTest(missing=missing):
                cfg['pilot']['capabilities']['s0'][missing]=False
                selected=timed.protocol(cfg)
                self.assertEqual(selected['scope'],'kv')
                self.assertIn(missing,selected['scope_reason'])
                with self.assertRaisesRegex(ValueError,missing):
                    timed.protocol(dict(cfg,requested_scope='full'))
                cfg['pilot']['capabilities']['s0'][missing]=True

    def test_missing_overwrite_blocks_every_scope(self):
        caps = {k:True for k in ['PING','DBSIZE','GET','SET']}
        for scope in ('kv','auto','full'):
            with self.subTest(scope=scope),self.assertRaisesRegex(ValueError,'overwrite'):
                pilot.supported(scope,{'service':caps})

    def test_distribution(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'binary'
            path.write_bytes(b'test')
            asset=dict(name='binary',digest='sha256:'+digest(path),browser_download_url='https://github.com/redis/redis/releases/download/fixture/binary')
            with patch('distribution.releases',return_value=[dict(tag_name='fixture',assets=[asset])]):
                self.assertTrue(distribution.identify('redis',path,digest(path),True))
                self.assertIsNone(distribution.identify('redis',path,'0'*64,True))
                self.assertIsNone(distribution.identify('redis',path,digest(path),False))

    def test_attested_build(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'binary'
            path.write_bytes(b'fixture')
            bundle=path.with_name('sha256:'+digest(path)+'.jsonl')
            bundle.write_text('fixture')
            with patch('distribution.shutil.which',return_value='gh'),patch('distribution.subprocess.run') as run:
                result=distribution.attested('redis',path,digest(path))
                self.assertEqual(result['asset_digest'],'sha256:'+digest(bundle))
                self.assertIn('--signer-repo',run.call_args.args[0])
                run.side_effect=OSError
                self.assertIsNone(distribution.attested('redis',path,digest(path)))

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
        with self.tsa() as (_,queries),patch('distribution.identify',side_effect=self.source):
            self.campaign(False)
            self.assertEqual(len(queries),2)

    @staticmethod
    def source(project,path,sha,online):
        if online:
            return dict(version='fixture',kind='official_binary',artifact='fixture',sha256=sha,
                        asset_digest='sha256:'+sha,
                        url='https://github.com/'+distribution.PROJECTS[project]+'/releases/download/fixture/fixture')

    def test_quality_notes_and_invalid_measurements(self):
        with self.tsa(),patch('distribution.identify',return_value=None):
            self.campaign(False,'unverified_origin')
        with self.tsa(),patch('distribution.identify',side_effect=self.source):
            self.campaign(False,'config_unverified')
            self.campaign(False,'wrong_mix')
            self.campaign(False,'noop')

    def test_full_replay(self):
        with self.tsa(),patch('distribution.identify',side_effect=self.source):
            self.campaign(False,full=True)

    def campaign(self,offline,fault=None,full=False):
        # Advance the synthetic run clock instead of sleeping for each window.
        # Verify real fixture tokens before mapping end time onto the same clock.
        import time
        original = attest.verify_time
        clock = None
        def stamp(file,*args,**kwargs):
            signed = original(file,*args,**kwargs)
            return signed + (6900 if file.stem=='COMPLETE' else 0)
        def now():
            nonlocal clock
            if clock is None:
                clock = time.time_ns()
            value = clock
            clock += next(increments)
            return value
        from itertools import cycle
        increments = cycle([3200000000 if full else 6200000000,1000000])
        with patch('bench.time') as timer,patch('attest.verify_time',side_effect=stamp):
            timer.time_ns.side_effect = now
            self.synthetic_run(offline,fault,full)

    def synthetic_run(self,offline,fault,full):
        def fake_window(plan,engine,case,folder):
            if case is None:
                return {k:True for k in [x[0] for x,_ in pilot.PROBES]+['SET EX','overwrite','increment','ordered_mget']}
            d=case['seconds']
            for phase, duration in [('measure',d),('warmup',1)]:
                import evidence
                args=case['args'].copy()
                args[args.index('--test-time')+1]=str(duration)
                bench.write(folder/(phase+'.argv'),args)
                n=2000000*duration
                ratio=args[args.index('--ratio')+1] if '--ratio' in args else '0:1'
                gets=n*int(ratio.split(':')[1])//sum(map(int,ratio.split(':')))
                if fault=='wrong_mix' and ratio=='1:1' and folder.parent.name=='raw':
                    gets=n
                bulk=case['size']+len(str(case['size']))+5
                rx = dict(counter=16,hash=bulk,list=bulk,zset=7,batch=4+4*bulk)
                size = rx[case['family']]*n if case['family'] in rx else bulk*gets+5*(n-gets)
                totals={'Count':n,'Ops/sec':2000000,'Connection Errors':0,'Misses/sec':0,'Hits/sec':0,
                        'Percentile Latencies':{'p50':.1,'p99':.2,'p99.9':.3},
                        'Time-Serie':{'0':{'Count':n,'Bytes RX':size}}}
                bench.write(folder/(phase+'.json'),{'ALL STATS':{'Totals':totals,
                    'Runtime':{'Interrupted':'false','Unanswered requests':0},
                    'Gets':{'Count':gets},'Sets':{'Count':n-gets},'CPU':{'avg_cpu_utilization_pct':20}},
                    'configuration':{'ratio':ratio,'key_pattern':case.get('pattern','R:R'),'expiry_range':'120:180'}})
            mem=dict(Pss=123,Pss_Anon=100,Pss_File=23)
            import tuning
            return dict(server_threads_selected=tuning.setting(engine,case['cores']),
                verified=case['keys'],completed=2000000*d,cpu_ns=1000000,
                samples=[[.3*d,mem],[.6*d,mem]],wall=d,
                runtime_before={'threads':1},runtime_after={'threads':1},
                expiry=dict(live=case['keys'],min_pttl_ms=119000,max_pttl_ms=179000),
                changed_keys=0 if fault=='noop' else case['keys'],
                config_before={} if fault=='config_unverified' else evidence.EXPECTED,
                config_after=evidence.EXPECTED,hz=100,thread_samples=[[0,{'1':0}],[1500000000,{'1':75}]])
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/'results'
            cfg,_=auto.config({k:k for k in auto.COMMANDS} if full else {'one':'redis','two':'valkey'})
            cfg['client']=__file__
            for name,e in cfg['engines'].items():
                path=Path(tmp)/name
                path.write_text(name)
                e['argv'][0]=str(path)
            layout = timed.resources({i:str(i) for i in range(32 if full else 4)},{})
            cmd = ['auto.py',*(['--offline'] if offline else []),'--scope','full' if full else 'kv','--run',str(root)]
            with (patch('auto.config',return_value=(cfg,[])),patch('sys.argv',cmd),
                  patch('pilot.window',fake_window),patch('bench.window',fake_window),
                  patch('bench.subprocess.check_output',return_value='mock'),patch('builtins.print'),
                  patch('two_hour.discover',return_value=layout),
                  patch('bench.os.sched_getaffinity',return_value=set(range(32))),
                  patch('bench.host',return_value=dict(cpu='fixture',ram='MemTotal: 10000 kB',quota={},kernel={},topology={str(i):str(i) for i in range(32 if full else 4)}))):
                if fault in ('wrong_mix','noop'):
                    with self.assertRaisesRegex(ValueError,'actual SET:GET|overwrite evidence'):
                        auto.main()
                    self.assertEqual(publication.read(root/'status.json')['state'],'INVALID')
                    self.assertFalse((root/'public').exists())
                    return
                auto.main()
                replay.verify(root,digest(root/'plan.json'),digest(root/'COMPLETE.json'))
            self.assertTrue((root/'report/index.html').is_file())
            plan=json.loads((root/'plan.json').read_bytes())
            self.assertNotIn('node',plan['host']['kernel'])
            self.assertIn('SwapUsed',json.loads((root/'raw/before.json').read_bytes())['memory'])
            self.assertTrue(json.loads((root/'verification.json').read_bytes())['recomputed'])
            self.assertFalse((root/'INCOMPLETE').exists())
            quality=publication.read(root/'report/quality.json')
            self.assertNotIn('state',quality)
            self.assertEqual(publication.read(root/'status.json')['state'],
                             'MISSING_TIMESTAMP' if offline else 'VERIFIED')
            if fault:
                self.assertIn(fault,quality['reasons'])
                self.assertTrue(publication.verify(root/'public')['publishable'])
                self.assertEqual(quality,publication.read(root/'public/report/quality.json'))
                return
            if not offline:
                self.assertTrue(publication.verify(root/'public')['publishable'])
                self.assertFalse((root/'public/plan.json').exists())
                self.assertTrue((root/'public/report/pareto.csv').is_file())
                import audit
                manifest = publication.read(root/'public/COMPLETE.json')
                report_dir = root/'public/report'
                if full:
                    self.assertEqual(len(publication.read(report_dir/'observations.json')['windows']),1900)
                self.assertNotIn(str(root.parent),(report_dir/'protocol.json').read_text())
                self.assertNotIn(str(root.parent),(report_dir/'observations.json').read_text())
                self.assertEqual(digest(report_dir/'protocol.json'),manifest['protocol_sha256'])
                # A fresh report hash by itself must not make edited decisions replay.
                file=report_dir/'decisions.csv'
                saved=file.read_bytes()
                file.write_bytes(saved.replace(b'unresolved',b'observed:one'))
                manifest['reports']['decisions.csv']=digest(file)
                with self.assertRaisesRegex(ValueError,'public replay mismatch'):
                    audit.verify(report_dir,manifest)
                file.write_bytes(saved)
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
