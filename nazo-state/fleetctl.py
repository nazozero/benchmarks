"""Coordinate eight fixed Linux hosts. Never provision or destroy an instance."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import tarfile
import tempfile
import time

import auto
import bench
import fleet
import hardware
import incremental
import increments as inc
import pages
import measurements
from measure import require
from suite import ROOT, digest


def inspect(name):
    cfg,missing=auto.config({name:name})
    require(not missing,'missing executables: '+', '.join(missing))
    for tool in ('fio','sysbench','rustc','openssl'):
        require(shutil.which(tool),'missing '+tool)
    cfg.update(incremental.resources(incremental.core_groups()),disk=str(Path.cwd()))
    cfg['host']=bench.host(cfg['server_cpus']+cfg['client_cpus'])
    machine=hardware.collect(cfg)
    machine['before']=hardware.snapshot()
    result=dict(campaign=inc.fingerprint(Path.cwd().name),environment=inc.environment(machine),devices=machine['storage']['devices'],
                client=digest(cfg['client']),groups=incremental.core_groups(),
                rust=subprocess.check_output(['rustc','-V'],text=True).strip(),
                baseline=fleet.baseline(cfg['disk']))
    bench.write(Path('preflight.json'),result)


def compare(reports):
    require(set(reports)==set(auto.COMMANDS),'one host per preset required')
    fleet.compare_baselines(reports)


def bundle(site,path):
    with tarfile.open(path,'w:gz') as tar:
        for pattern in ('*.py','*.rs','*.js','*.html','correctness/*.py'):
            for src in ROOT.glob(pattern):
                tar.add(src,'tool/'+src.relative_to(ROOT).as_posix())
        for key in (*pages.STATIC,*pages.ARCHIVE):
            tar.add(site/key,'history/'+key)
        for batch in measurements.BATCHES:
            key='resp/measurements/'+batch
            tar.add(site/key,'history/'+key)


def verify_member(root,name):
    require(not (root/'INCOMPLETE').exists(),'incomplete host')
    proof=root/'increment'
    p,_=inc.verify_batch(proof)
    require(list(p['engines'])==[name] and p['engines'][name]['project']==name and
            p.get('fleet',{}).get('policy')==fleet.POLICY,'incorrect assignment')
    raw=root/'raw'
    index=raw/'SHA256.json'
    require(digest(index)==json.loads((proof/'COMPLETE.json').read_bytes())['raw_sha256'],
            'raw inventory digest mismatch')
    actual={f.relative_to(raw).as_posix():digest(f) for f in raw.rglob('*') if f.is_file() and f!=index}
    require(actual==json.loads(index.read_bytes()),'raw archive mismatch')
    return p


def merge(site,root):
    plans={n:verify_member(root/n,n) for n in auto.COMMANDS}
    compare({n:p['fleet'] for n,p in plans.items()})
    active={n:inc.cohort(p,n) for n,p in plans.items()}
    require(all(p['tool']==next(iter(plans.values()))['tool'] for p in plans.values()),'different benchmark sources')
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        incremental.assemble(site,Path(tmp),[root/n/'increment' for n in plans],None,active=active)
        dst=root/'site'
        if dst.exists():
            require(bench.inventory(dst)==bench.inventory(Path(tmp)/'site'),'existing report differs')
        else:
            (Path(tmp)/'site').rename(dst)


def ssh(host,cmd,**kwargs):
    return subprocess.run(['ssh','-o','BatchMode=yes','-o','ConnectTimeout=15','-o','ServerAliveInterval=15',
                           host,cmd],check=True,**kwargs)


def parallel(hosts,worker):
    with ThreadPoolExecutor(max_workers=8) as pool:
        jobs={pool.submit(worker,n,h):n for n,h in hosts.items()}
        return {jobs[j]:j.result() for j in as_completed(jobs)}


def coordinate(hosts,site,root,resume):
    require(set(hosts)==set(auto.COMMANDS) and len(set(hosts.values()))==8 and
            all(re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.@:-]*',h) for h in hosts.values()),
            'expected eight distinct SSH destinations')
    state=root/'session.json'
    if not resume:
        root.mkdir(parents=True)
        bench.write(state,dict(token=secrets.token_hex(10),hosts=hosts))
    session=json.loads(state.read_bytes())
    require(session['hosts']==hosts and re.fullmatch('[0-9a-f]{20}',session['token']),'wrong session')
    remote='resp-'+session['token']
    cd='cd '+remote+' && '
    if not resume:
        archive=root/'inputs.tar.gz'
        bundle(site,archive)
        def prepare(name,host):
            with archive.open('rb') as stream:
                out=ssh(host,'umask 077 && mkdir '+remote+' && '+cd+
                        'tar -xzf - && python3 -B tool/auto.py --incremental --fixed --history history --preset '+name+' >preview.json && python3 -B tool/fleetctl.py inspect '+name+' && cat preflight.json',
                        stdin=stream,stdout=subprocess.PIPE,timeout=420)
            return json.loads(out.stdout)
        reports=parallel(hosts,prepare)
        bench.write(root/'baselines.json',reports)
        compare(reports)
        require(all(r['campaign']==inc.fingerprint(remote) for r in reports.values()),'wrong preflight session')
        (root/'ready').touch()
    require((root/'ready').is_file(),'baseline preflight not completed')
    reports=json.loads((root/'baselines.json').read_bytes())
    compare(reports)
    def worker(name,host):
        expected=dict(reports[name],policy=fleet.POLICY)
        target=root/name
        if target.exists():
            require(verify_member(target,name)['fleet']==expected,'different host preflight')
            return
        run='python3 -B tool/auto.py --incremental --fixed --preset '+name+' --history history --run output'
        # A remote marker survives a lost SSH connection. Collection never restarts a run.
        if not resume:
            ssh(host,cd+'(nohup sh -c "if '+run+'; then touch done; else touch failed; fi" >campaign.log 2>&1 </dev/null & echo $! >campaign.pid)')
        failures=0
        while True:
            try:
                status=ssh(host,cd+'(if test -f done; then echo done; elif test -f failed; then echo failed; elif test -s campaign.pid && kill -0 "$(cat campaign.pid)" 2>/dev/null; then echo running; else echo stopped; fi)',
                           capture_output=True,text=True,timeout=45).stdout.strip()
                failures=0
            except (subprocess.CalledProcessError,subprocess.TimeoutExpired):
                failures+=1
                if failures>=5:
                    raise
                time.sleep(15)
                continue
            if status=='done':
                break
            require(status=='running',name+': inspect '+remote+'/campaign.log')
            time.sleep(20)
        with tempfile.TemporaryDirectory(dir=root) as temp:
            path=Path(temp)/'output.tar.gz'
            with path.open('wb') as stream:
                ssh(host,cd+'cd output && test ! -e INCOMPLETE && tar -czf - raw increment selection.json',stdout=stream)
            with tarfile.open(path) as tar:
                for member in tar:
                    require(member.isfile() or member.isdir(),'unexpected archive entry')
                    tar.extract(member,temp,filter='data')
            require(verify_member(Path(temp),name)['fleet']==expected,'different host preflight')
            path.unlink()
            Path(temp).rename(target)
        print(name,'verified locally',flush=True)
    parallel(hosts,worker)
    merge(site,root)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=['inspect','run','collect','merge'])
    parser.add_argument('input')
    parser.add_argument('--history',type=Path)
    parser.add_argument('--out',type=Path)
    args=parser.parse_args()
    if args.action=='inspect':
        inspect(args.input)
    else:
        require(args.history is not None,'provide --history gh-pages-checkout')
        if args.action=='merge':
            merge(args.history,Path(args.input))
        else:
            require(args.out is not None,'provide --out')
            coordinate(json.loads(Path(args.input).read_bytes()),args.history,args.out,args.action=='collect')
