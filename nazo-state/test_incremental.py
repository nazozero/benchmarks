"""No Redis, server process, client load or external timestamps required."""
import copy
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import audit
import auto
import bench
import datasets
import extended
import incremental
import increments as inc
import measurements
import tuning
import pages
from suite import digest,canonical


def archived(folder):
    plan=json.loads((folder/'A48/report/protocol.json').read_bytes())
    machine=json.loads((folder/'A48/report/observations.json').read_bytes())['machine']
    for b in measurements.BATCHES:
        plan['engines'].update(json.loads((folder/b/'report/protocol.json').read_bytes())['engines'])
    env=inc.environment(machine)
    return dict(machine=machine,engines=plan['engines'],environment=env,client_sha256=plan['client_sha256'],
                driver=dict(binary='b'*64,source=digest(extended.RUST)),cases=inc.cases(env['server'],env['client']),
                contract='memory',client_busy_limit_pct=95,warmup=1,settle=.1,rounds=12,seed=2026,unsupported={})


def fake_proof(case,meta,i):
    def phase(seconds):
        return dict(count=len(case['commands'])*256,requests=len(case['cycle'])*256,clients=128,
                    elapsed_ns=seconds*10**9,cycles=256,histogram=[[42,len(case['commands'])*256]])
    measure=phase(2)
    row=dict(**meta,started_ns=i*4*10**9,ended_ns=(i+1)*4*10**9,verified=case['keys'],
             wall=2.01,cpu_ns=10**9,completed=measure['count'],
             runtime_before={'threads':2},runtime_after={'threads':2},
             config_before={},config_after={},samples=[[.4,{'Pss':2048}],[1,{'Pss':2048}]],
             thread_samples=[[0,{'1':5}],[1500000000,{'1':70}]],hz=100)
    if case['family']=='dataset':
        row['changed_keys']=int(case['op']=='MIX')
        if 'bulk' in case:
            row['bulk']={phase:dict(case['bulk'],checked=case['keys'],elapsed_ns=100,
                              changed=row['changed_keys'] if phase=='verify' else 0)
                         for phase in ('preload','verify')}
    proof=audit.sanitize(row,measure,phase(1))
    proof['row']['control']=meta['control']
    return proof


@unittest.skipUnless(os.environ.get('RESP_SCALING_ARCHIVE'), 'published RESP evidence not supplied')
class ScalingArchive(unittest.TestCase):
    def test_signed_reuse(self):
        root=Path(os.environ['RESP_SCALING_ARCHIVE'])
        batches=[*incremental.sources(root/'measurements'),root/'retest022']
        counts={}
        records,by_source,plans,engines={},{},[],{}
        for batch in batches:
            prior,_=inc.ingest(batch,records,by_source)
            plans.append(prior)
            engines.update(prior['engines'])
            name,=prior['engines']
            plan={k:v for k,v in prior.items() if k not in ('fleet','dataset')}
            plan['profile']=inc.SCALING
            plan['cases']=inc.matrix(plan)
            plan['reuse'],plan['pending']=inc.select(plan,records)
            plan['unsupported']={}
            inc.validate(plan)
            self.assertEqual((len(plan['reuse']),len(plan['pending'])),(14,26),name)
            counts[name]=len(list(inc.windows(plan)))
            changed=dict(plan,client_sha256='0'*64)
            self.assertFalse(any('-kv-' in c for c in inc.select(changed,records)[0]))
        self.assertEqual((len(counts),sum(counts.values())),(8,2912))
        for base,expected in [(plans[0],98),(plans[-1],14)]:
            p=dict(plan,engines=engines,client_sha256=base['client_sha256'],driver=base['driver'])
            summary=incremental.select(p,records)
            self.assertEqual(sum(x['reused'] for x in summary.values()),expected)
            diff=incremental.client_differences(p,records,plans)
            self.assertEqual(sum(map(len,diff.values())),112-expected)
            self.assertEqual(len(list(inc.windows(p))),(320-expected)*14)
            for field,count in [('client_sha256',2),('driver',12)]:
                changed=dict(p,**{field:'0'*64})
                self.assertEqual(sum(map(len,inc.select(changed,records)[0].values())),expected//14*count)
            self.assertFalse(inc.select(dict(p,preparation=dict(source='0'*64)),records)[0])
            self.assertFalse(inc.select(dict(p,l3_domains=[]),records)[0])
            rebuilt=dict(p,client_sha256='0'*64,driver=dict(p['driver'],binary='0'*64))
            self.assertFalse(inc.select(rebuilt,records)[0])
            # Replay must resolve each borrowed row from the signed source.
            for case in p['cases']:
                for n,ref in p['reuse'].get(case['name'],{}).items():
                    self.assertEqual(by_source[ref][inc.key(p,n,case)]['source'],ref)


class Matrix(unittest.TestCase):
    @unittest.skipUnless(shutil.which('rustc'), 'Rust compiler unavailable')
    def test_reproducible_driver(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            a,b=root/'a',root/'b'
            a.mkdir()
            b.mkdir()
            for d in (a,b):
                shutil.copyfile(extended.RUST,d/'cycle.rs')
            env = dict(RESP_RUST_SOURCE_ROOT=str(a))
            # MSVC otherwise embeds the current timestamp in the PE header.
            if os.name == 'nt' and 'windows-msvc' in subprocess.check_output(['rustc','-vV'],text=True):
                env['LINK'] = os.environ.get('LINK','') + ' /Brepro'
            with patch.dict(os.environ,env):
                old=incremental.compile_client(a,a/'cycle.rs')[1]
                rebuilt=incremental.compile_client(b,b/'cycle.rs')[1]
                self.assertEqual(old,rebuilt)

    def test_scaling(self):
        for maximum in (1, 3, 4, 8, 16, 24):
            env=dict(server=list(range(maximum)),client=list(range(maximum,maximum+24)))
            plan=dict(environment=env,controls=inc.SAMPLED,profile=inc.SCALING,
                      core_groups=[],preparation=dict(source='a'*64))
            matrix=inc.matrix(plan)
            self.assertEqual(len(matrix),10*len(inc.tiers(maximum)))
            for n in inc.tiers(maximum):
                group=[c for c in matrix if c['cores']==n]
                self.assertEqual({c['name'].split('-')[2].upper() for c in group},
                                 {'GET','SET','MIX','READ95','MGET','INCR','HSET','ZADD'})
                for op in ('get','set'):
                    pair=[c for c in group if '-kv-'+op+'-' in c['name']]
                    self.assertEqual([c['pipeline'] for c in pair],[1,16])
                    for c in pair:
                        args=c['args']
                        self.assertEqual(int(args[1])*int(args[3]),128)
                        self.assertEqual(args[args.index('--pipeline')+1],str(c['pipeline']))
                        self.assertEqual((c['size'],c['keys'],c['seconds']),(64,8192,3))
                    self.assertEqual(pair[0]['args'][:5]+pair[0]['args'][6:],
                                     pair[1]['args'][:5]+pair[1]['args'][6:])
            with self.assertRaises(ValueError):
                inc.matrix(dict(plan,controls=None))

    def test_scaling_reuse(self):
        import fleet
        env=dict(server=list(range(16)),client=list(range(16,40)))
        plan=dict(environment=env,controls=inc.SAMPLED,profile=inc.SCALING,
                  core_groups=[],preparation=dict(source='a'*64),
                  engines={f'db{i}':dict(sha256=str(i)*64,launch_sha256='f'*64) for i in range(8)},
                  client_sha256='c'*64,driver={},contract='memory',seed=2026,rounds=12,
                  warmup=1,settle=.1,unsupported={})
        plan['cases']=inc.matrix(plan)
        records={inc.key(plan,n,fleet.duration(c,3)):dict(source='old',status='measured')
                 for c in inc.cases(env['server'],env['client']) for n in plan['engines']}
        reuse,plan['pending']=inc.select(plan,records)
        self.assertEqual((len(reuse),len(plan['pending'])),(14,26))
        windows={}
        for _,c,row in inc.windows(plan):
            self.assertNotIn(c['name'],reuse)
            windows.setdefault((c['name'],row['arm']),[[],[]])[int(row['control'])].append(row['round'])
        self.assertEqual(len(windows),208)
        for rounds,controls in windows.values():
            self.assertEqual(rounds,list(range(1,13)))
            self.assertEqual([int(r>6) for r in controls],[0,1])
        record=records[inc.key(plan,'db0',plan['cases'][1])]
        record['status']='unsupported'
        self.assertEqual(inc.select(plan,records)[1][plan['cases'][1]['name']],['db0'])

    def test_quota_retry(self):
        with patch('incremental.time.sleep'), patch('incremental.cache_domains',return_value=None), \
             patch('incremental.timed.cpu_groups',side_effect=lambda:iter([Path('/nested')])):
            with patch('incremental.timed.quotas',side_effect=[{}, {'cpu':'max 100000'}]):
                self.assertEqual(incremental.resources([[0],[1]]),inc.layout([[0],[1]],['max 100000']))
            with patch('incremental.timed.quotas',return_value={}):
                with self.assertRaisesRegex(ValueError,'unknown CPU quota'):
                    incremental.resources([[0],[1]])

    def test_dynamic_layout(self):
        for budget,target in [(16,8),(24,8),(32,12),(48,16),(64,24),(96,32),(128,48),(256,96)]:
            for width in (1,2):
                groups=[list(range(i,budget,budget//width)) for i in range(budget//width)]
                result=inc.layout(groups,['max 100000'])
                server,client=result['server_cpus'],result['client_cpus']
                self.assertEqual((len(server),len(client)),(target,budget-target))
                self.assertTrue(all(not(set(g)&set(server) and set(g)&set(client)) for g in groups))
                cases=inc.cases(server,client)
                self.assertEqual(sorted({c['cores'] for c in cases}),inc.tiers(target))
                for c in cases:
                    if 'args' in c:
                        self.assertEqual(c['threads']*int(c['args'][3]),1 if '-c1-' in c['name'] else 128)
                        self.assertLessEqual(c['threads'],len(client))
                if budget==64:
                    self.assertEqual(inc.tiers(target),[1,4,8,16,24])
                    self.assertEqual(len(cases),40)
                    self.assertEqual(cases[0]['threads'],32)
                if budget==96:
                    self.assertEqual(cases[0]['threads'],64)

    def test_irregular_smt_and_quota(self):
        groups=[[2,50],[4],[6,54],[8,56],[9,57]]
        result=inc.layout(groups,['max 100','790 100','850 100'])
        self.assertEqual(result,dict(server_cpus=[2,4,50],client_cpus=[6,8,9,54]))
        self.assertEqual(inc.layout([[0,4],[2,6]],['200 100']),dict(server_cpus=[0],client_cpus=[2]))
        for bad in ([[1,2]],[[1,2],[2,3]],[[1],[]]):
            with self.assertRaises(ValueError):
                inc.layout(bad,[])
        with self.assertRaises(ValueError):
            inc.layout(groups,['199 100'])

    @unittest.skipUnless(hasattr(os,'sched_getaffinity'),'Linux affinity')
    def test_host_core_isolation(self):
        groups=incremental.core_groups()
        self.assertEqual(sorted(i for g in groups for i in g),sorted(os.sched_getaffinity(0)))
        if len(groups)>=2:
            layout=incremental.resources(groups)
            a,b=map(set,(layout['server_cpus'],layout['client_cpus']))
            self.assertTrue(all(not(a.intersection(g) and b.intersection(g)) for g in groups))

    def test_linux_dataset_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            for name,value in [('memory.max','max'),('memory.high','4096'),('memory.current','1000')]:
                (root/name).write_text(value)
            with patch('datasets.controller_groups',return_value=[root]):
                self.assertEqual(datasets.headroom(),[3096])
            for name,value in [('level','3'),('size','32768K'),('type','Unified'),('shared_cpu_list','0-15')]:
                (root/name).write_text(value)
            with patch.object(Path,'glob',return_value=[root]):
                self.assertEqual(datasets.cache_bytes(0),('0-15',32*datasets.MIB))

    def test_bulk_receipt(self):
        settings=datasets.bulk_settings(range(32))
        self.assertEqual(settings,dict(workers=8,depth=256))
        self.assertEqual(datasets.bulk_settings(range(2))['workers'],2)
        case=dict(keys=4096,bulk=settings)
        receipt=dict(settings,checked=4096,changed=0,elapsed_ns=100)
        datasets.check_transfer(case,'preload',receipt)
        for field in ('workers','depth','checked','elapsed_ns'):
            with self.assertRaises(ValueError):
                datasets.check_transfer(case,'verify',{**receipt,field:0})
        with self.assertRaises(ValueError):
            datasets.check_transfer(case,'preload',dict(receipt,changed=1))

    def test_dataset_sizes(self):
        mb=datasets.MIB
        m=dict(server=[0,1],before={'memory':{'MemAvailable':8192*mb}},ram=8192*mb,limit=None)
        f=dict(l3=[['0-1',32*mb]]*2,remaining=[])
        s=datasets.sizes(m,f)
        self.assertEqual((s['small'],s['large']),(4*mb,1024*mb))
        f['remaining']=[1500*mb]
        self.assertEqual(datasets.sizes(m,f)['large'],256*mb)
        f['l3']=[['0',64*mb],['1',64*mb]]
        self.assertIn('skipped',datasets.sizes(m,f))
        f['remaining']=[]
        self.assertEqual(datasets.sizes(m,f)['l3_bytes'],128*mb)
        f['l3'][0]=['',0]
        self.assertIn('skipped',datasets.sizes(m,f))
        cases=datasets.workloads(16,s)
        self.assertEqual(len(cases),6)
        for c in cases:
            self.assertEqual(c['value_bytes'],1024)
            if c['op']=='MIX':
                with self.assertRaises(ValueError):
                    datasets.verify_changes(c,20,0)

    def test_distinct_workloads(self):
        cases=inc.cases(list(range(16)),list(range(16,48)))+datasets.workloads(16,dict(small=4<<20,large=1<<30))
        inc.check_distinct(cases)
        for family in ('kv','extended','dataset'):
            case=next(c for c in cases if c['family']==family)
            with self.assertRaisesRegex(ValueError,'duplicate workload'):
                inc.check_distinct([case,dict(case,name='renamed')])
        queue=next(c for c in cases if c.get('op')=='queue')
        spec=extended.definition('queue')
        reverse=copy.deepcopy(spec)
        reverse['cycle'].reverse()
        reverse['cycle'][1][-1]=False
        with patch('extended.definition',side_effect=[spec,reverse]):
            with self.assertRaisesRegex(ValueError,'duplicate workload'):
                inc.check_distinct([queue,dict(queue,name='pop-only',op='RPOP')])

    def test_extended(self):
        cases=extended.workloads(16,128)
        self.assertEqual(len(set(c['name'] for c in cases)),19)
        for case in cases:
            op=case['op']
            self.assertEqual(case['cores'],16)
            self.assertNotIn('EVAL',case['commands'])
            self.assertTrue(case['commands'])
            self.assertNotEqual(extended.script(op,0)[1],extended.script(op,1)[1])
            self.assertTrue(extended.script(op,0)[2])
        self.assertEqual(cases[-1]['commands'],['LPUSH','RPOP'])
        self.assertEqual(cases[-2]['commands'].count('ZINCRBY'),6)
        self.assertEqual(cases[-2]['commands'].count('ZRANGE'),3)
        self.assertEqual(cases[-2]['commands'].count('ZREVRANK'),1)

    def test_histogram_and_cycles(self):
        c=extended.workloads(16,128)[0]
        raw=dict(count=1000,requests=2000,cycles=1000,elapsed_ns=2000000000,clients=128,
                 histogram=[[2,500],[9,490],[99,10]])
        r=extended.stats(raw,c,2)
        self.assertEqual([r[k] for k in ('ops_s','p50_us','p99_us','p999_us')],[500,2,9,99])
        for bad in [dict(count=0),dict(requests=1000),dict(clients=64),dict(histogram=[[9,999]]),
                    dict(histogram=[[5,500],[1,500]]),dict(elapsed_ns=1)]:
            with self.assertRaises(ValueError):
                extended.stats(dict(raw,**bad),c,2)

    def test_launch_identity(self):
        cfg=dict(client=__file__,engines={'demo':dict(argv=[__file__,'{port}'],project=None)})
        plan=incremental.make_plan(cfg,dict(server=[0],client=[1]),{})
        self.assertEqual(cfg['engines']['demo']['sha256'],digest(__file__))
        plan['pending']={c['name']:['demo'] for c in plan['cases']}
        with tempfile.TemporaryDirectory() as folder, patch('incremental.window',return_value={}) as launch:
            incremental.probe(cfg,plan,Path(folder))
            self.assertEqual(launch.call_count,1)
            self.assertEqual(len(launch.call_args.args[0]['probe_cases']),19)
            self.assertEqual(launch.call_args.args[1]['sha256'],digest(__file__))

    def test_probes(self):
        from unittest.mock import MagicMock
        for op in extended.OPS:
            replies=[v.start if isinstance(v,range) else v for _,v in extended.probe_steps(op)]
            with patch('extended.socket.create_connection',return_value=MagicMock()), patch('extended.read',side_effect=replies):
                self.assertIsNone(extended.probe(0,op))
        for reply in [0,extended.ReplyError('ERR unknown command GETDEL')]:
            with patch('extended.socket.create_connection'), patch('extended.read',side_effect=lambda f,it=iter([extended.OK,reply]):next(it)):
                if reply==0:
                    with self.assertRaises(ValueError):
                        extended.probe(0,'GETDEL')
                else:
                    self.assertEqual(extended.probe(0,'GETDEL'),'GETDEL')

    def test_thread_policy(self):
        for kind in (*tuning.FLAGS,'custom'):
            for n in (1,2,3,4,8,16):
                options=tuning.candidates(kind,n)
                self.assertTrue(all(1<=k<=n for k in options))
                schedule=list(tuning.schedule(kind,n))
                trials=[dict(workload=w,threads=k,ops_s=100) for w,k in schedule]
                self.assertEqual(tuning.choose(kind,n,trials),min(options))
                if schedule:
                    with self.assertRaises(ValueError):
                        tuning.choose(kind,n,trials[:-1])
                    for r in trials:
                        if r['threads']==max(options):
                            r['ops_s']=400 if r['workload']=='get' else 10
                    self.assertEqual(tuning.choose(kind,n,trials),min(options))
        cfg,_=auto.config({'a':'redis','b':'valkey','c':'keydb','d':'kevy',
                           'e':['demo','{port}','--workers={threads}']})
        for name,expected in [('a',['--io-threads','3']),('b',['--io-threads','3']),
                              ('c',['--server-threads','3']),('e',['--workers=3'])]:
            e=cfg['engines'][name]
            argv=tuning.arguments(dict(e,trial_threads=3),4)
            self.assertEqual(argv[-len(expected):],expected)
            self.assertNotIn('3',e['argv'])
        self.assertEqual(tuning.arguments(cfg['engines']['d'],4),cfg['engines']['d']['argv'])

    @unittest.skipUnless(shutil.which('rustc'),'Rust compiler unavailable')
    def test_setup_protocol(self):
        import socket
        import prepare
        from measure import START
        from correctness.wire import pack
        rows=[(['SET','k','a'],b'OK')]*256+[
            (['GET','k'],(b'a',b'b')),(['GET','counter'],None),
            (['LRANGE','list',0,-1],[b'a']),(['SADD','s','m'],1)]
        with tempfile.TemporaryDirectory() as tmp, socket.socket() as listener:
            binary,_=incremental.compile_client(Path(tmp),prepare.RUST)
            recipe=Path(tmp)/'fixture'
            self.assertEqual(prepare.compile_rows(recipe,rows),260)
            listener.bind(('127.0.0.1',0))
            listener.listen()
            listener.settimeout(5)
            with subprocess.Popen([str(binary),str(listener.getsockname()[1]),str(recipe)],
                                  stdout=subprocess.PIPE) as proc:
                conn,_=listener.accept()
                with conn,conn.makefile('rb') as stream:
                    conn.settimeout(5)
                    for group,replies in [(rows[:256],b'+OK\r\n'*256),
                        (rows[256:],extended.wire(b'b')+extended.wire(str(START+7).encode())+
                         extended.wire([b'a'])+b':1\r\n')]:
                        expected=b''.join(pack(cmd) for cmd,_ in group)
                        self.assertEqual(stream.read(len(expected)),expected)
                        conn.sendall(replies)
                self.assertEqual(json.loads(proc.communicate(timeout=5)[0]),[260,8])
                self.assertEqual(proc.returncode,0)

    def test_sampled_balance(self):
        from collections import Counter
        for n in range(1,10):
            names=list('abcdefghi'[:n])
            rounds=inc.schedule({'case':names},{},2026,inc.SAMPLED)['case']
            for half in (rounds[:6],rounds[6:]):
                self.assertEqual(sorted(k for row in half for k,aa in row if aa),names)
            for row in rounds:
                self.assertEqual(sorted(k for k,aa in row if not aa),names)
            if n<=4:
                for pos in zip(*[[k for k,aa in row if not aa] for row in rounds]):
                    self.assertEqual(set(Counter(pos).values()),{12//n})

    def test_balanced(self):
        for n in range(1,10):
            names=list('abcdefghi'[:n])
            rounds=inc.schedule({'case':names},{},2026)['case']
            self.assertEqual(len(rounds),12)
            for row in rounds:
                self.assertEqual(sorted(k for k,aa in row if not aa),names)
                self.assertTrue(any(aa for _,aa in row))

    def test_unsupported_never_scored(self):
        rows=inc.schedule({'x':['a','b']},{'x':{'a':'GETDEL'}},2026)
        self.assertTrue(all(name=='b' for row in rows['x'] for name,_ in row))
        self.assertEqual(inc.schedule({'x':['a']},{'x':{'a':'GETDEL'}},2026),{})


@unittest.skipUnless(os.getenv('RESP_TEST_PAGES'),'set RESP_TEST_PAGES to an archived gh-pages checkout')
class Replay(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.site=Path(os.environ['RESP_TEST_PAGES']).resolve()
        cls.folder=cls.site/'resp/measurements'
        cls.records=inc.history(cls.folder)

    def setUp(self):
        self.p=archived(self.folder)
        self.p['reuse'],self.p['pending']=inc.select(self.p,self.records)

    def test_release_comparison(self):
        if not (self.site/'resp/retest').exists():
            self.skipTest('no second release')
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)/'measurements'
            rows=inc.replay(self.folder,folder)
            versions={r['db']:r['version'] for r in rows}
            self.assertEqual((versions['nazo'],versions['nazo020']),('v0.1.2','v0.2.0'))
            latest=(self.site/'resp/retest022').exists()
            if latest:
                self.assertEqual(versions['nazo022'],'v0.2.2')
            current=(self.site/'resp/retest023').exists()
            if current:
                self.assertEqual(versions['nazo023'],'v0.2.3')
            updated=(self.site/'resp/retest024').exists()
            if updated:
                self.assertEqual(versions['nazo024'],'v0.2.4')
            self.assertEqual(len({(r['case'],r['db']) for r in rows}),44*(9+latest+current+updated))
            hosts=json.loads((folder/'fleet.json').read_bytes())
            ack=json.loads((folder/'ack-no/result.json').read_bytes())
            self.assertEqual(hosts['nazo']['modes']['everysec'],ack['everysec'])
            self.assertNotEqual(hosts['nazo']['original_everysec'],ack['everysec'])
            if current:
                corrected=json.loads((folder.parent/'ack023/result.json').read_bytes())['everysec']
                self.assertEqual(hosts['nazo023']['modes']['everysec'],corrected)
                self.assertNotEqual(hosts['nazo023']['original_everysec'],corrected)
            if (self.folder/'kivi-ack').exists():
                corrected=json.loads((folder/'kivi-ack/result.json').read_bytes())['everysec']
                self.assertEqual(hosts['kividb']['modes']['everysec'],corrected)
                self.assertNotEqual(hosts['kividb']['original_everysec'],corrected)
            self.assertEqual(set(hosts),set(versions))

    def test_original(self):
        self.assertEqual(len(self.records),152)
        self.assertEqual(len(self.p['cases']),38)
        self.assertEqual(len(self.p['pending']),19)
        self.assertEqual(sum(map(len,self.p['reuse'].values())),152)
        for n,e in self.p['engines'].items():
            self.assertEqual(e['launch_sha256'],inc.fingerprint(auto.COMMANDS[n][1]))
        inc.validate(self.p)
        self.assertEqual(sum(not x['control'] for _,_,x in inc.windows(self.p)),8*19*12)

    def test_display_name_does_not_force_retest(self):
        case=self.p['cases'][0]
        renamed=dict(case,name='renamed')
        self.assertEqual(inc.key(self.p,'redis',case),inc.key(self.p,'redis',renamed))
        self.assertIn('redis',inc.select(dict(self.p,cases=[renamed]),self.records)[0]['renamed'])

    def test_invalidations(self):
        for k in ('sha256','launch_sha256'):
            p=copy.deepcopy(self.p)
            p['engines']['nazo'][k]='1'*64
            reuse,pending=inc.select(p,self.records)
            self.assertEqual(sum(map(len,reuse.values())),133)
            self.assertEqual(sum('nazo' in rows for rows in pending.values()),38)
            self.assertEqual(sum('redis' in rows for rows in pending.values()),19)
        for field,value in [('client_sha256','other'),('environment',{}),('warmup',2)]:
            self.assertFalse(inc.select(dict(self.p,**{field:value}),self.records)[0])
        p=copy.deepcopy(self.p)
        p['cases'][0]['seconds']=5
        self.assertEqual(sum(map(len,inc.select(p,self.records)[0].values())),144)

    def test_thread_reuse(self):
        p=self.p
        env=p['environment']
        cfg,_=auto.config({n:n for n in p['engines']})
        cfg.update(server_cpus=env['server'],client_cpus=env['client'])
        def fake(plan,engine,case,path):
            k=engine['trial_threads']
            self.assertEqual(case['cores'],len(plan['server_cpus']))
            bench.write(path/'measure.json',{'ALL STATS':{'Totals':{'Ops/sec':1000-abs(4-k)}}})
            return {}
        with tempfile.TemporaryDirectory() as tmp:
            tuning.calibrate(cfg,p['engines'],Path(tmp),fake)
        p['thread_policy']=tuning.POLICY
        incremental.select(p,self.records)
        for n in ('redis','valkey','keydb'):
            self.assertTrue(all(n in p['reuse'][c['name']] for c in p['cases'] if c['cores']==1))
            self.assertTrue(all(n in p['pending'][c['name']] for c in p['cases'] if c['cores']==16))
        self.assertTrue(all('keydb' in p['reuse'][c['name']] for c in p['cases'] if c['cores']==4))
        self.assertEqual(sum('garnet' in r for r in p['reuse'].values()),19)
        fresh=archived(self.folder)
        self.assertEqual(incremental.restore_tuning(fresh,cfg,[p]),[])
        fresh=archived(self.folder)
        fresh['engines']['redis']['sha256']='0'*64
        self.assertEqual(incremental.restore_tuning(fresh,cfg,[p]),['redis'])
        p['engines']['redis']['tuning']['tiers']['16']['selected']=1
        with self.assertRaisesRegex(ValueError,'selection mismatch'):
            inc.validate(p)

    def test_cpu_request_time(self):
        for row in self.records.values():
            self.assertAlmostEqual(row['server_pct'],100*row['cpu_cores']/row['cores'])
        for n in ('redis','valkey'):
            row=next(r for r in self.records.values() if r['db']==n and
                     r['case']=='cpu16-kv-get-64B-8192keys-c128-p16')
            self.assertAlmostEqual(row['cpu_cores'],1,places=2)
            self.assertAlmostEqual(row['server_pct'],6.26,places=2)

    def test_cohort_binding(self):
        p=copy.deepcopy(self.p)
        p['engines']['nazo']['sha256']='d'*64
        self.assertNotEqual(inc.cohort(p,'nazo'),inc.cohort(self.p,'nazo'))
        self.assertEqual(inc.cohort(p,'redis'),inc.cohort(self.p,'redis'))
        p['driver']['binary']='c'*64
        self.assertNotEqual(inc.cohort(p,'redis'),inc.cohort(self.p,'redis'))

    def test_upgraded_service(self):
        p=self.p
        p['engines']['nazo'].update(sha256='d'*64,version='test-upgrade',origin=None)
        p['reuse'],p['pending']=inc.select(p,self.records)
        original=json.loads((self.folder/'N48/report/observations.json').read_bytes())['windows']
        base={(x['row']['case'],x['row']['round']):x for x in original if x['row']['arm']=='nazo'}
        proofs=[]
        for i,(_,case,meta) in enumerate(inc.windows(p)):
            if case['family']=='extended':
                proof=fake_proof(case,meta,i)
            else:
                proof=copy.deepcopy(base[case['name'],meta['round']])
                proof['row'].update(meta,started_ns=i*4*10**9,ended_ns=(i+1)*4*10**9)
            proofs.append(proof)
        m=dict(started_ns=0,ended_ns=len(proofs)*4*10**9)
        fresh=inc.summarize(p,proofs,m,'test')
        self.assertEqual(len(fresh),171)
        merged=inc.merge(p,{**self.records,**fresh})
        self.assertEqual(len(merged),304)
        self.assertEqual({(x['version'],x['source']) for x in merged if x['db']=='nazo'},
                         {('test-upgrade','test')})

    def test_round_trip(self):
        p=self.p
        c=p['cases'][-1]['name']
        p['unsupported']={c:{'redis':'RPOP'}}
        proofs=[fake_proof(case,meta,i) for i,(_,case,meta) in enumerate(inc.windows(p))]
        m=dict(started_ns=0,ended_ns=len(proofs)*4*10**9)
        proofs[0]['row']['thread_samples']=[]
        add=inc.summarize(p,proofs,m,'test')
        self.assertTrue(all(r['cpu_cores']==.5 for r in add.values() if r['status']=='measured'))
        records={**self.records,**add}
        rows=inc.merge(p,records)
        self.assertEqual(len(rows),304)
        self.assertEqual(sum(r['status']=='unsupported' for r in rows),1)
        self.assertEqual(inc.select(p,records)[1],{c:['redis']})
        with self.assertRaises(ValueError):
            inc.summarize(p,proofs[:-1],m,'test')
        proofs[0]['measure']['histogram'][0][1]+=1
        with self.assertRaises(ValueError):
            inc.summarize(p,proofs,m,'test')
        p['reuse'][p['cases'][0]['name']]['nazo']='bad'
        with self.assertRaises(ValueError):
            inc.merge(p,records)

    def include_pairs(self):
        p=self.p
        facts=dict(l3=[['0-15',32*datasets.MIB]]*16,remaining=[])
        p['dataset']=dict(facts=facts,bulk=datasets.bulk_settings(p['machine']['client']),sizes=datasets.sizes(p['machine'],facts),
                          driver=dict(binary='f'*64,source=digest(datasets.RUST)))
        p['cases'].extend(inc.dataset_cases(p))
        p['reuse'],p['pending']=inc.select(p,self.records)
        return p

    def test_dataset_reuse(self):
        p=self.p
        records={inc.key(p,n,c):dict(status='measured',source='test')
                 for n in p['engines'] for c in p['cases']}
        self.include_pairs()
        reuse,pending=inc.select(p,records)
        self.assertEqual((len(reuse),len(pending)),(38,6))
        p['dataset']['sizes']['large']*=2
        with self.assertRaises(ValueError):
            inc.validate(p)

    def test_topology_replay_and_expanded_calibration(self):
        p=self.p
        p['core_groups']=[[i,i+1] for i in range(0,48,2)]
        inc.validate(p)
        self.assertEqual(sum(map(len,inc.select(p,self.records)[0].values())),152)
        groups=[[i,i+1] for i in range(0,64,2)]
        p['core_groups']=groups
        cfg,_=auto.config({n:n for n in p['engines']})
        cfg.update(inc.layout(groups,[]))
        p['machine'].update(physical=32,logical=64,allowed=64,effective=64,
                            server=cfg['server_cpus'],client=cfg['client_cpus'])
        p['environment']=inc.environment(p['machine'])
        p['cases']=inc.cases(cfg['server_cpus'],cfg['client_cpus'])
        def fake(plan,engine,case,path):
            self.assertEqual(len(plan['server_cpus']),case['cores'])
            bench.write(path/'measure.json',{'ALL STATS':{'Totals':{'Ops/sec':1000}}})
        with tempfile.TemporaryDirectory() as tmp:
            tuning.calibrate(cfg,p['engines'],Path(tmp),fake,levels=inc.tiers(24))
        p['thread_policy']=tuning.POLICY
        incremental.select(p,self.records)
        self.assertFalse(p['reuse'])
        self.assertEqual(set(p['engines']['redis']['tuning']['tiers']),{'1','4','8','16','24'})
        groups[0][1],groups[-1][1]=groups[-1][1],groups[0][1]
        with self.assertRaises(ValueError):
            inc.validate(p)

    def test_split_compatibility(self):
        p=self.include_pairs()
        peer=copy.deepcopy(p)
        peer['dataset']['facts']['remaining']=[2**35]
        inc.compatible(peer,p)
        peer['dataset']['driver']['binary']='d'*64
        with self.assertRaises(ValueError):
            inc.compatible(peer,p)
        peer=copy.deepcopy(p)
        peer['dataset']['facts']['l3'][0][0]='0-7'
        with self.assertRaises(ValueError):
            inc.compatible(peer,p)

    def test_split(self):
        p=self.include_pairs()
        cfg=dict(server_cpus=p['environment']['server'],engines=p['engines'])
        parts=incremental.split_services(cfg,p,self.records,['redis','valkey','keydb'],self.folder)
        a,b=[set(names) for names,_ in parts]
        self.assertFalse(a&b)
        self.assertEqual(a|b,set(p['engines']))
        self.assertEqual(len(a),4)
        self.assertTrue(all(seconds>0 for _,seconds in parts))

    def test_build_with_mock_tokens(self):
        p=self.include_pairs()
        p['controls']=inc.SAMPLED
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            d=root/'proof'
            d.mkdir()
            for name in inc.PROOFS:
                if name not in ('plan.json','observations.json','COMPLETE.json'):
                    (d/name).write_bytes(b'offline test only')
            p['signer_sha256']=digest(d/'signer.pem')
            bench.write(d/'plan.json',p)
            proofs=[fake_proof(case,meta,i) for i,(_,case,meta) in enumerate(inc.windows(p))]
            # Distinct repeat latency must not alter the formal median.
            for item in proofs:
                if item['row']['control']:
                    item['measure']['histogram'][0][0]=84
            bench.write(d/'observations.json',proofs)
            bench.write(d/'COMPLETE.json',dict(kind='resp-increment-v1',plan_sha256=digest(d/'plan.json'),
                observations_sha256=digest(d/'observations.json'),plan_time=digest(d/'plan.tsr'),
                started_ns=0,ended_ns=len(proofs)*4*10**9))
            import attest
            orig,token=attest.verify_local,attest.verify_time
            def fake(f,*args,**kwargs):
                if (f.parent/'signer.pem').read_bytes()==b'offline test only':
                    return 0 if f.name=='plan.json' else len(proofs)*4
                return token(f,*args,**kwargs)
            def verify(f):
                if (f.parent/'signer.pem').read_bytes()!=b'offline test only':
                    orig(f)
            with patch('attest.verify_time',fake),patch('attest.verify_local',verify):
                incremental.assemble(self.site,root,[d],p)
                folder=root/'site/resp/measurements'
                rows=json.loads((folder/'summary.json').read_bytes())
                self.assertEqual(len(rows),352)
                self.assertIn('Repeatability',(root/'site/resp/analysis.html').read_text(encoding='utf8'))
                self.assertEqual(sum(r.get('aa_ops_s_pct')==0 for r in rows),200)
                for r in rows:
                    if 'aa_p99_us_pct' in r:
                        self.assertEqual(r['p99_us'],42)
                        self.assertAlmostEqual(r['aa_p99_us_pct'],200/3)
                self.assertIn('1024 MiB',(root/'site/resp/workloads.html').read_text(encoding='utf8'))
                self.assertEqual(sum(x['source'] in measurements.BATCHES.values() for x in rows),152)
                self.assertIn('44', (root/'site/resp/results.html').read_text(encoding='utf8'))
                self.assertFalse(inc.select(p,{**self.records,**inc.verify_batch(d)[1]})[1])
                (d/'observations.json').write_bytes(b'[]')
                with self.assertRaises(ValueError):
                    inc.verify_batch(d)
            with self.assertRaises(Exception):
                inc.verify_batch(next(incremental.sources(folder)))
