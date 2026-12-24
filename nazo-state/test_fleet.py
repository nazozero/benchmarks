"""Offline only. No servers, baseline commands, network or load generation."""
import copy
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import auto
import bench
import datasets
import extended
import fleet
import fleetctl
import incremental
import increments as inc
import test_incremental as fixtures
from suite import digest


def sample_plan():
    return dict(cases=[fleet.duration(c,3) for c in inc.cases(list(range(24)),list(range(24,64)))+
                       datasets.workloads(24,dict(small=4<<20,large=1<<30))],
                environment=dict(server=list(range(24))),engines={'redis':{'sha256':'a'*64}},
                unsupported={})


class Fixed(unittest.TestCase):
    def test_jobs(self):
        p=sample_plan()
        self.assertEqual(len(p['cases']),46)
        self.assertTrue(all(c['seconds']==3 for c in p['cases']))
        for mode in fleet.MODES:
            jobs=list(fleet.jobs(p,mode))
            self.assertEqual(len(jobs),1 if mode=='memory' else 113)
            self.assertEqual(jobs[-1][1]['seconds'],300)
            for _,case,_ in jobs[:-1]:
                self.assertEqual(case['seconds'],{'everysec':8,'always':5}[mode])
            for _,case,_ in jobs:
                if 'args' in case:
                    self.assertEqual(case['args'][case['args'].index('--test-time')+1],str(case['seconds']))
            if mode!='memory':
                for op in fleet.OPS:
                    rows=[m for k,c,m in jobs if k==op]
                    self.assertEqual(sum(r['control'] for r in rows),2)
                    self.assertEqual([r['round'] for r in rows if not r['control']],list(range(1,13)))

    def test_policies(self):
        cfg,_=auto.config({n:n for n in auto.COMMANDS})
        before=copy.deepcopy(cfg)
        for name,e in cfg['engines'].items():
            for mode in fleet.MODES[1:]:
                d=fleet.engine_for(e,mode)
                if (name,mode)==('dragonfly','always'):
                    self.assertIsNone(d)
                else:
                    self.assertEqual(d['persistence'],mode)
                    self.assertNotIn('--no-aof',d['argv'])
                    if name=='garnet':
                        self.assertEqual('--aof-commit-wait' in d['argv'],mode=='always')
                    if name in ('redis','valkey','keydb'):
                        self.assertEqual(d['argv'].count('--appendonly'),1)
                        self.assertEqual(d['argv'][-1],mode)
        self.assertEqual(cfg,before)

    def test_baselines(self):
        reports={n:dict(campaign='a'*64,environment={},groups=[],devices=[],client='x',rust='r',
                       baseline=dict.fromkeys(fleet.BASE,100)) for n in auto.COMMANDS}
        fleetctl.compare(reports)
        reports['redis']['campaign']='b'*64
        with self.assertRaisesRegex(ValueError,'inconsistent campaign'):
            fleetctl.compare(reports)
        reports['redis']['campaign']='a'*64
        reports['redis']['baseline']['cpu_events_s']=40
        with self.assertRaises(ValueError):
            fleetctl.compare(reports)
        reports['redis']['baseline']['cpu_events_s']=100
        reports['redis']['groups']=[[0,1]]
        with self.assertRaises(ValueError):
            fleetctl.compare(reports)

    def test_collect_only(self):
        import tarfile
        from types import SimpleNamespace
        hosts={n:'host-'+n for n in auto.COMMANDS}
        reports={n:dict(campaign='a'*64,environment={},groups=[],devices=[],client='x',rust='r',
                        baseline=dict.fromkeys(fleet.BASE,100)) for n in hosts}
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            bench.write(root/'session.json',dict(hosts=hosts,token='a'*20))
            bench.write(root/'baselines.json',reports)
            (root/'ready').touch()
            def remote(host,cmd,**kw):
                self.assertNotIn('nohup',cmd)
                if 'tar -czf' in cmd:
                    with tarfile.open(fileobj=kw['stdout'],mode='w:gz') as f:
                        f.add(root/'ready','selection.json')
                return SimpleNamespace(stdout='done')
            def check(folder,n):
                self.assertTrue((folder/'selection.json').is_file())
                return dict(fleet=dict(reports[n],policy=fleet.POLICY))
            with patch('fleetctl.ssh',side_effect=remote) as ssh,patch('fleetctl.verify_member',side_effect=check),patch('fleetctl.merge') as merge:
                fleetctl.coordinate(hosts,None,root,True)
                self.assertEqual(ssh.call_count,16)
                ssh.reset_mock()
                fleetctl.coordinate(hosts,None,root,True)
                ssh.assert_not_called()
                self.assertEqual(merge.call_count,2)

    def test_mode_validation(self):
        with patch('fleet.rpc',return_value=[b'appendfsync',b'everysec']):
            with self.assertRaises(ValueError):
                fleet.confirm(0,{'project':'redis','persistence':'always'})


@unittest.skipUnless(os.getenv('RESP_TEST_PAGES'),'need signed archive fixtures')
class Replay(unittest.TestCase):
    def test_signed_layout(self):
        site=Path(os.environ['RESP_TEST_PAGES']).resolve()
        folder=site/'resp/measurements'
        p=fixtures.archived(folder)
        name='redis'
        p['engines']={name:p['engines'][name]}
        p['core_groups']=[[i,i+1] for i in range(0,48,2)]
        facts=dict(l3=[['0-15',32<<20]]*16,remaining=[])
        p['dataset']=dict(facts=facts,sizes=datasets.sizes(p['machine'],facts),
                          driver=dict(source=digest(datasets.RUST),binary='b'*64),
                          bulk=datasets.bulk_settings(p['machine']['client']))
        p['fleet']=dict(campaign='a'*64,policy=fleet.POLICY,baseline=dict.fromkeys(fleet.BASE,10),
                        environment=p['environment'],groups=p['core_groups'],client=p['client_sha256'],
                        devices=p['machine']['storage']['devices'],rust='test')
        p.update(controls=inc.SAMPLED,reuse={})
        p['cases']=inc.matrix(p)
        p['pending']={c['name']:[name] for c in p['cases']}
        inc.validate(p)
        original=json.loads((folder/'A48/report/observations.json').read_bytes())['windows']
        by_case={x['row']['case']:x for x in original if x['row']['arm']==name}
        now=0

        def proof(case,meta,mode):
            nonlocal now
            sec=case['seconds']
            if case['family'] in ('extended','dataset'):
                item=fixtures.fake_proof(case,meta,0)
                item['measure']['elapsed_ns']=sec*10**9
            else:
                item=copy.deepcopy(by_case[case['name']])
                t=item['measure']['ALL STATS']['Totals']
                t['Ops/sec']=t['Count']/sec
                if sec==300:
                    for j in range(3,sec+1):
                        t['Time-Serie'][str(j)]={'Count':0,'Bytes RX':0}
            row=item['row']
            row.update(meta,started_ns=now,wall=sec+.01,samples=[[sec*.3,{'Pss':2048}],[sec*.6,{'Pss':2048}]])
            now+=(sec+2)*10**9
            row['ended_ns']=now
            if mode!='memory':
                row.update(persistence=mode,confirmation='config')
                for k in ('config_before','config_after'):
                    row[k]['appendonly']='yes'
                for k in ('runtime_before','runtime_after'):
                    row[k]['aof_enabled']='1'
            return item

        memory=[proof(c,m,'memory') for _,c,m in inc.windows(p)]
        extras={}
        for mode in fleet.MODES:
            entry=extras[mode]=dict(status='ok')
            if mode!='memory':
                entry['recovery']=dict(ack=4096,missing=1,corrupt=0,restart_ns=100,
                                       confirmation='config',started_ns=now,ended_ns=now+1000)
                now+=1000
            entry['windows']=[proof(c,m,mode) for _,c,m in fleet.jobs(p,mode)]
        m=dict(started_ns=0,ended_ns=now)
        self.assertEqual(len(inc.summarize(p,memory,m,'test')),44)
        end=memory[-1]['row']['ended_ns']
        results=fleet.analyze(p,extras,m,end)
        self.assertEqual(len(results['always']['cases']),8)
        self.assertEqual(results['always']['recovery']['missing'],1)
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            d=root/'proof'
            d.mkdir()
            for f in inc.PROOFS:
                if f not in ('plan.json','observations.json','COMPLETE.json'):
                    (d/f).write_bytes(b'fixture')
            p['signer_sha256']=digest(d/'signer.pem')
            bench.write(d/'plan.json',p)
            bench.write(d/'observations.json',dict(memory=memory,additional=extras))
            bench.write(d/'COMPLETE.json',dict(m,kind='resp-increment-v1',plan_sha256=digest(d/'plan.json'),
                         plan_time=digest(d/'plan.tsr'),observations_sha256=digest(d/'observations.json')))
            import attest
            original_time,original_verify=attest.verify_time,attest.verify_local
            def fake_time(f,*args,**kw):
                if (f.parent/'signer.pem').read_bytes()==b'fixture':
                    return 0 if f.name=='plan.json' else now//10**9
                return original_time(f,*args,**kw)
            def fake_verify(f):
                if (f.parent/'signer.pem').read_bytes()!=b'fixture':
                    original_verify(f)
            with patch('attest.verify_time',fake_time),patch('attest.verify_local',fake_verify):
                incremental.assemble(site,root,[d],p)
            html=(root/'site/resp/results.html').read_text(encoding='utf8')
            self.assertIn('SIGKILL',html)
            self.assertIn('always uses 5 s',(root/'site/resp/methods.html').read_text(encoding='utf8'))
            for label in ('everysec · 8 s','always · 5 s','Continuous MIX · 5 minutes','持续混合读写 · 5 分钟'):
                self.assertIn(label,html)
            self.assertIn('persistence.csv',html)
        first=extras['always']['windows'][0]['row']
        first['persistence']='everysec'
        with self.assertRaisesRegex(ValueError,'wrong persistence'):
            fleet.analyze(p,extras,m,end)
        first['persistence']='always'
        extras['always']['windows'].pop()
        with self.assertRaises(ValueError):
            fleet.analyze(p,extras,m,end)
