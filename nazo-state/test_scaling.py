"""Synthetic windows, real local OpenSSL signatures. No service or network."""
from collections import Counter
from copy import deepcopy
import json
from pathlib import Path
import os
import tempfile
import unittest
from unittest.mock import Mock,patch

import attest
import checkpoint
import fleet
import fleetctl
import scaling


class ReportMerge(unittest.TestCase):
    def test_distinct_builds_and_duplicate_windows(self):
        from scaling_report import combine
        old = dict(db='redis',version='sha256-aaa',case='get',ops_s=10)
        extra = dict(old,case='set')
        rebuilt = dict(old,version='sha256-bbb')
        merged = combine([old],[dict(old,ops_s=20),extra,rebuilt])
        self.assertEqual(merged,[old,dict(extra,supplemental=True),
                                 dict(rebuilt,db='redis@sha256-bbb',supplemental=True)])
        self.assertEqual(len(merged),len({(r['db'],r['case']) for r in merged}))


def host(names,slot):
    return dict(slot=slot,members=sorted(names),binaries=dict.fromkeys(names,'x'),
                campaign='a'*64,modules=[{'Part Number':'A','count':4,'Size':'32 GB','Speed':'4800 MT/s','Type':'DDR5'}],
                devices=[dict(model='NVMe',bytes=100)],groups=[[0],[1]],rust='1',
                environment={'server':[0],'client':[1]},client='client',
                baseline=dict.fromkeys(fleet.BASE,100))


class Placement(unittest.TestCase):
    def test_cycle_cache_survives_commit(self):
        import extended
        cache={}
        case=extended.workloads(8,2)[0]
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            work=root/'pending'
            work.mkdir()
            setup=Mock()
            checks=extended.prepare_cached(cache,case,work/'cycle.txt',setup)
            work.rename(root/'committed')
            work.mkdir()
            self.assertEqual(checks,extended.prepare_cached(cache,case,work/'cycle.txt',setup))
            self.assertEqual((work/'cycle.txt').read_bytes(),(root/'committed/cycle.txt').read_bytes())
            self.assertEqual(setup.call_count,2)

    def test_l3_isolation(self):
        import increments as inc
        groups=[[i,i+24] for i in range(24)]
        domains=[str(i//6) for i in range(24)]
        layout=inc.layout(groups,[],domains)
        self.assertEqual(len(layout['server_cpus']),16)
        self.assertEqual(len(layout['client_cpus']),24)
        self.assertEqual(set(layout['client_cpus']),set(range(12,24))|set(range(36,48)))
        with self.assertRaises(ValueError):
            inc.layout(groups,[],['single']*24)

    def test_test_volume(self):
        session=dict(token='1'*20,volume='/srv/resp-bench')
        remote=fleetctl.remote_dir(session)
        self.assertEqual(remote,'/srv/resp-bench/resp-'+'1'*20)
        self.assertEqual(fleetctl.volume_guard(remote),'mountpoint -q /srv/resp-bench && ')
        with self.assertRaises(ValueError):
            fleetctl.remote_dir(dict(session,volume='/srv/../root'))

    def test_restart_address_only(self):
        for args in (['--port','8123'],['--port=8123'],['127.0.0.1:8123']):
            argv=['server',*args,'--dir','/tmp/8123','--aof']
            with patch('fleet.socket.socket') as sock:
                sock.return_value.__enter__.return_value.getsockname.return_value=('127.0.0.1',8912)
                port,updated=fleet.restart_arguments(8123,argv)
            self.assertEqual(port,8912)
            self.assertEqual(updated[-3:],argv[-3:])
            self.assertTrue(updated[-4].endswith('8912'))

    def test_priority(self):
        calls=[]
        def steps(n):
            for r in range(1,13):
                yield (0,r,0,0)
                calls.append(n)
        first=['nazo','kividb','dragonfly','garnet']
        fleetctl.rotate({n:steps(n) for n in fleetctl.auto.COMMANDS},first=first)
        self.assertEqual(Counter(calls[:48]),dict.fromkeys(first,12))
        self.assertFalse(set(first)&set(calls[48:]))

    def test_balanced(self):
        for n in range(1,8):
            old=fleetctl.assign(['h'+str(i) for i in range(n)])
            for more in range(1,9-n):
                extra=['extra'+str(i) for i in range(more)]
                new=scaling.redistribute(old,extra,set())
                counts=Counter(new.values())
                self.assertEqual(len(counts),n+more)
                self.assertLessEqual(max(counts.values())-min(counts.values()),1)
                self.assertTrue(all(new[k]==old[k] or new[k] in extra for k in new))
        old=fleetctl.assign(['a'])
        new=scaling.redistribute(old,['b'],{'redis','nazo'})
        self.assertEqual(new['redis'],new['nazo'])
        self.assertEqual(Counter(new.values()),{'a':5,'b':3})
        with self.assertRaises(ValueError):
            scaling.redistribute(old,['a'],set())

    def test_mismatch_never_pauses_source(self):
        old=fleetctl.assign(['src'])
        base=host(old,'a')
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            (root/'ready').touch()
            (root/'session.json').write_text(json.dumps(dict(token='1'*20,hosts=old)))
            (root/'baselines.json').write_text(json.dumps(dict.fromkeys(old,base)))
            for k in ('modules','devices','environment','rust','groups','client','binaries'):
                wrong=host(old,'b')
                wrong[k]=dict.fromkeys(old,'changed') if k=='binaries' else None
                with patch('fleetctl.prepare_host',return_value=wrong),patch('scaling.pause') as stop:
                    with self.assertRaises(ValueError):
                        scaling.change(root,None,['new'],'expand',fleetctl)
                    stop.assert_not_called()
                    self.assertFalse((root/'handoff').exists())

    def test_controller(self):
        old=fleetctl.assign(['src'])
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            (root/'ready').touch()
            (root/'session.json').write_text(json.dumps(dict(token='1'*20,hosts=old)))
            (root/'baselines.json').write_text(json.dumps(dict.fromkeys(old,host(old,'a'))))
            with patch('fleetctl.prepare_host',side_effect=lambda r,d,h,n,**kw:host(n,h)),patch('scaling.pause'),\
                    patch('scaling.transfer') as copy,patch('fleetctl.coordinate') as start:
                copy.side_effect=OSError('interrupted')
                with self.assertRaises(OSError):
                    scaling.change(root,None,['dst'],'expand',fleetctl)
                self.assertEqual(json.loads((root/'session.json').read_bytes())['hosts'],old)
                start.assert_not_called()
                copy.reset_mock(side_effect=True)
                scaling.change(root,None,['dst'],'expand',fleetctl)
                self.assertEqual(copy.call_count,4)
                self.assertEqual(Counter(start.call_args.args[0].values()),{'src':4,'dst':4})
                self.assertTrue(start.call_args.kwargs['restart'])


@unittest.skipUnless(os.name=='posix','Linux fsync, OpenSSL stdin')
class Resume(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)

    def init(self,n):
        root=self.root/n
        (root/'raw').mkdir(parents=True)
        proof=root/'increment'
        proof.mkdir()
        (proof/'plan.json').write_text(n)
        return attest.keys(proof)

    def test_8_to_4_plus_4(self):
        mapping=fleetctl.assign(['a'])
        keys={n:self.init(n) for n in mapping}
        calls=[]
        journals={}
        ticks={}
        keys_order=[(0,i,0,0) for i in range(1,13)]+[(1,13,0,1),(2,0,0,0),(2,1,0,1)]
        original=host(mapping,'a')
        def stream(n,placement):
            j=journals[n]=checkpoint.Journal(self.root/n,keys[n],placement)
            ticks[n]=[]
            for i,key in enumerate(keys_order):
                def run(path):
                    t=len(calls)
                    calls.append((n,key))
                    (path/'values').write_text(str(i))
                    return {'start':t,'end':t+1}
                row=yield from j.step(key,str(i),run)
                ticks[n].append((key,row['start'],row['end']))
            j.complete_prefix()
        before=dict(host=original,epoch=0,members=sorted(mapping))
        hold=Mock()
        hold.exists.side_effect=lambda:len(calls)==43
        with self.assertRaises(fleetctl.Paused):
            fleetctl.rotate({n:stream(n,before) for n in mapping},hold)
        prefix=calls.copy()
        after=scaling.redistribute(mapping,['b'],set())
        for h in ('a','b'):
            names=sorted(n for n in mapping if after[n]==h)
            place=dict(host=original if h=='a' else host(names,h),epoch=1,members=names)
            fleetctl.rotate({n:stream(n,place) for n in names})
        self.assertEqual(calls[:43],prefix)
        self.assertEqual(len(set(calls)),len(calls))
        self.assertEqual(len(calls),8*len(keys_order))
        plans={}
        for n,j in journals.items():
            p=plans[n]=dict(fleet=dict(original,policy=fleet.POLICY),engines={n:dict(sha256='x')},_timeline=ticks[n])
            p['_stages']=fleet.stages(p,dict(stages=j.stages))
        fleet.check_rotation(plans)
        bad=deepcopy(plans)
        corrupt=next(iter(bad.values()))
        corrupt['_stages'][0]['count']-=1
        with self.assertRaises(ValueError):
            fleet.stages(corrupt,dict(stages=corrupt['_stages']))

    def test_runner_resume_across_modes(self):
        import incremental
        import extended
        import bench
        from contextlib import ExitStack
        from suite import digest
        root=self.root
        engine=dict(project='redis',argv=['fake','--appendonly','no'],sha256='abc')
        cfg=dict(engines={'redis':engine},server_cpus=[0])
        plan=dict(engines={'redis':dict(project='redis',sha256='abc')},fleet={},
                  driver=dict(source=digest(extended.RUST)))
        case=dict(cores=1,name='test')
        meta=dict(arm='redis',control=False,round=1,position=1)
        calls=[]
        def fake(cfg,engine,case,path):
            calls.append((engine.get('persistence','memory'),case is None))
            if case is None:
                return dict(ack=4096)
            for phase in ('measure','warmup'):
                bench.write(path/(phase+'.json'),{})
            return dict(verified=1)
        with ExitStack() as stack:
            for target in ('incremental.verify_runtime','incremental.probe','increments.validate',
                           'increments.summarize','fleet.analyze'):
                stack.enter_context(patch(target))
            def offline_sign(f,k):
                attest.sign(f,k,False)
                f.with_suffix('.tsr').write_bytes(b'offline fixture')
            stack.enter_context(patch('incremental.signed',side_effect=offline_sign))
            stack.enter_context(patch('attest.verify_time',return_value=0))
            stack.enter_context(patch('distribution.identify',return_value=None))
            stack.enter_context(patch('measure.window',side_effect=fake))
            stack.enter_context(patch('audit.sanitize',side_effect=lambda r,*a:dict(row=r)))
            stack.enter_context(patch('increments.windows',return_value=[('001-000-00',case,meta)]))
            stack.enter_context(patch('fleet.jobs',return_value=[('stability',case,meta)]))
            # Standalone scaling must retain the original signer and replay
            # committed windows after a failed final host check.
            standalone=root/'single'
            standalone.mkdir()
            single={k:v for k,v in plan.items() if k!='fleet'}
            with patch('incremental.verify_runtime',side_effect=[None,ValueError('unknown CPU quota')]):
                with self.assertRaisesRegex(ValueError,'unknown CPU quota'):
                    list(incremental.run_steps(cfg,single,standalone,'local'))
            proof=standalone/'increment'
            original=(proof/'signer.pem').read_bytes()
            frozen=json.loads((proof/'plan.json').read_bytes())
            list(incremental.run_steps(cfg,frozen,standalone,'local'))
            self.assertEqual(calls,[('memory',False)])
            self.assertEqual(original,(proof/'signer.pem').read_bytes())
            attest.verify_local(proof/'COMPLETE.json')
            calls.clear()
            first=incremental.run_steps(cfg,plan,root,dict(epoch=0))
            for _ in range(4):
                next(first)
            first.close()
            self.assertEqual(len(calls),3)
            frozen=json.loads((root/'increment/plan.json').read_bytes())
            list(incremental.run_steps(cfg,frozen,root,dict(epoch=1)))
            self.assertEqual(calls,[('memory',False),('memory',False),('everysec',True),
                                    ('everysec',False),('always',True),('always',False)])
            data=json.loads((root/'increment/observations.json').read_bytes())
            self.assertEqual([s['count'] for s in data['stages']],[3,3])
            self.assertEqual(checkpoint.verify_copy(root),data['stages'][-1]['head'])

    def test_archive_pipe_and_copy_check(self):
        from types import SimpleNamespace
        private=self.init('redis')
        root=self.root/'redis'
        (root/'resume.pem').write_bytes(private)
        (root/'start.json').write_text('{}')
        attest.sign(root/'increment/plan.json',private,False)
        journal=checkpoint.Journal(root,private,dict(epoch=0))
        list(journal.step((0,1,0,0),'one',lambda p:dict(valid=True)))
        (self.root/'src/run/output').mkdir(parents=True)
        (self.root/'dst/run').mkdir(parents=True)
        root.rename(self.root/'src/run/output/redis')
        # Replace only the network transport. Use real shells, tar and signatures.
        wrapper=self.root/'ssh'
        wrapper.write_text('''#!/bin/sh
while [ "$1" = -o ]; do shift 2; done
cd "$MOCK_HOSTS/$1" || exit 1
exec sh -c "$2"
''')
        wrapper.chmod(0o700)
        def ssh(host,cmd,**kw):
            if 'verify-copy' in cmd:
                with patch('attest.verify_time',return_value=1):
                    return SimpleNamespace(stdout=checkpoint.verify_copy(self.root/host/'run/output/redis'))
            return fleetctl.ssh(host,cmd,**kw)
        with patch.dict(os.environ,PATH=str(self.root)+':'+os.environ['PATH'],MOCK_HOSTS=str(self.root)):
            scaling.transfer(SimpleNamespace(ssh=ssh,volume_guard=fleetctl.volume_guard),'run','src','dst','redis')
        dest=self.root/'dst/run/output/redis'
        self.assertEqual((dest/'resume.pem').read_bytes(),private)
        self.assertEqual((dest/'raw/one/receipt.json').read_bytes(),b'{"valid":true}\n')

    def test_partial_tamper_and_gap(self):
        private=self.init('redis')
        root=self.root/'redis'
        def journal():
            return checkpoint.Journal(root,private,{'epoch':0})
        j=journal()
        with self.assertRaises(OSError):
            list(j.step((0,), 'first',Mock(side_effect=OSError())))
        self.assertFalse((root/'raw/first').exists())
        self.assertEqual(list(j.step((0,),'first',lambda p:dict(ok=True))),[(0,)])
        self.assertEqual(list(j.step((1,),'second',lambda p:dict(ok=True))),[(1,)])
        fail=Mock(side_effect=AssertionError('must not rerun'))
        (root/'raw/first/receipt.json').write_text('{}')
        with self.assertRaises(ValueError):
            list(journal().step((0,),'first',fail))
        (root/'raw/first').rename(root/'removed')
        with self.assertRaises(ValueError):
            list(journal().step((0,),'first',fail))
        fail.assert_not_called()
