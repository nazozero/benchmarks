"""Coordinate one or more Linux hosts. Never provision or destroy an instance."""
import argparse
import checkpoint
import os
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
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


def inspect(names):
    cfg,missing=auto.config({n:n for n in names})
    require(not missing,'missing executables: '+', '.join(missing))
    for tool in ('fio','sysbench','rustc','openssl'):
        require(shutil.which(tool),'missing '+tool)
    cfg.update(incremental.resources(incremental.core_groups()),disk=str(Path.cwd()))
    cfg['host']=bench.host(cfg['server_cpus']+cfg['client_cpus'])
    machine=hardware.collect(cfg)
    machine['before']=hardware.snapshot()
    with tempfile.TemporaryDirectory() as tmp:
        drivers=[incremental.compile_client(Path(tmp),source)[1] for source in
                 (incremental.extended.RUST,incremental.prepare.RUST,incremental.datasets.RUST)]
    first=os.environ.get('RESP_FIRST','').split()
    require(set(first)<=auto.COMMANDS.keys(),'invalid priority group')
    result=dict(l3_domains=incremental.cache_domains(incremental.core_groups()),first=first,members=names,slot=secrets.token_hex(12),modules=machine['modules'],
                drivers=drivers,tool=bench.source(),binaries={n:digest(e['argv'][0]) for n,e in cfg['engines'].items()},campaign=inc.fingerprint(Path.cwd().name),environment=inc.environment(machine),devices=machine['storage']['devices'],
                client=digest(cfg['client']),groups=incremental.core_groups(),
                rust=subprocess.check_output(['rustc','-V'],text=True).strip(),
                baseline=fleet.baseline(cfg['disk']))
    bench.write(Path('preflight.json'),result)


def compare(reports):
    require(set(reports)==set(auto.COMMANDS),'missing service preflight')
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


def assign(hosts):
    if isinstance(hosts,list):
        require(1<=len(hosts)<=len(auto.COMMANDS) and len(set(hosts))==len(hosts),
                'supply one to eight distinct hosts')
        # Spread automatic calibration and put the shorter single-policy
        # service last. Never tune the allocation using measured outcomes.
        order=['redis','valkey','keydb','garnet','nazo','kividb','kevy','dragonfly']
        hosts={name:hosts[i%len(hosts)] for i,name in enumerate(order)}
    require(isinstance(hosts,dict) and set(hosts)==set(auto.COMMANDS) and
            all(re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.@:-]*',h) for h in hosts.values()),
            'expected SSH destinations for all presets')
    return hosts


class Paused(Exception):
    pass


def rotate(streams,hold=None,first=()):
    # Advance at most one window at a time. A missing command cannot shift
    # another service to a different round. Rotate the first service per round.
    names=sorted(streams,key=lambda n:(n not in first,n))
    try:
        ready={n:next(streams[n],None) for n in names}
        while any(k is not None for k in ready.values()):
            later,key=min((n not in first,k) for n,k in ready.items() if k is not None)
            wave=[n for n in names if (n not in first)==later]
            for n in fleet.rotation(wave,key):
                if ready[n]==key:
                    if hold is not None and key[0]<4 and hold.exists():
                        raise Paused
                    after=next(streams[n],None)
                    require(after is None or after>key,'out-of-order host window')
                    ready[n]=after
    finally:
        for stream in streams.values():
            stream.close()


def host_run(names):
    import fcntl
    from types import SimpleNamespace
    preflight=json.loads(Path('preflight.json').read_bytes())
    generation=int(os.environ.get('RESP_EPOCH','0'))
    require(set(names)<=set(preflight['members']),'changed assignment')
    first=preflight.get('first',[])
    os.environ['RESP_ISOLATE_L3']='1' if preflight.get('l3_domains') else '0'
    placement=dict(epoch=generation,members=names,host=preflight)
    with open('/tmp/nazo-resp-benchmark.lock','a') as lock,tempfile.TemporaryDirectory() as tmp:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        shared=dict(folder=Path(tmp),placement=placement)
        inc.history(Path('history/resp/measurements'))
        streams={}
        for n in names:
            if (Path('output')/n/'verified').exists():
                continue
            cfg,missing=auto.config({n:n})
            cfg['disk']=str(Path.cwd())
            args=SimpleNamespace(fixed=True,history=Path('history'),previous=[],split=None,run=Path('output')/n)
            streams[n]=incremental.execute_steps(args,cfg,missing,shared)
        try:
            rotate(streams,Path('hold'),first)
        except Paused:
            raise SystemExit(75)


def prepare_host(root,remote,host,names,staging=False):
    session=json.loads((root/'session.json').read_bytes())
    first=session.get('first',[])
    isolation='1' if session.get('isolate_l3') else '0'
    require(set(first)<=auto.COMMANDS.keys(),'unknown priority service')
    with (root/'inputs.tar.gz').open('rb') as stream:
        # A failed preflight or interrupted copy has no worker PID. Keep the
        # inactive directory private and allow a retry without replacing a worker.
        retry=('if test -d '+remote+'; then test ! -e '+remote+'/campaign.pid && '
               'backup=$(mktemp -d) && mv '+remote+' "$backup/" || exit 1; fi; ') if staging else ''
        out=ssh(host,'umask 077; '+volume_guard(remote)+'true || exit 1; '+retry+'mkdir '+remote+' && cd '+remote+
                ' && tar -xzf - && export RESP_ISOLATE_L3='+isolation+' && python3 -B tool/auto.py --incremental --fixed --history history --preset '+
                names[0]+' >preview.json && RESP_FIRST="'+ ' '.join(first)+'" python3 -B tool/fleetctl.py inspect '+','.join(names)+' && cat preflight.json',
                stdin=stream,stdout=subprocess.PIPE,timeout=600)
    return json.loads(out.stdout)


def remote_dir(session):
    volume=session.get('volume')
    if volume is not None:
        require(re.fullmatch(r'/[a-zA-Z0-9_-]+(?:/[a-zA-Z0-9_-]+)*',volume),'invalid mount path')
    return (volume+'/' if volume else '')+'resp-'+session['token']


def volume_guard(remote):
    return ('mountpoint -q '+remote.rsplit('/',1)[0]+' && ') if '/' in remote else ''


def coordinate(hosts,site,root,resume,restart=False,volume=None,first=(),isolate_l3=False):
    hosts=assign(hosts)
    groups={h:sorted(n for n,v in hosts.items() if v==h) for h in sorted(set(hosts.values()))}
    state=root/'session.json'
    if not resume:
        root.mkdir(parents=True)
        bench.write(state,dict(token=secrets.token_hex(10),hosts=hosts,volume=volume,first=sorted(set(first)),isolate_l3=isolate_l3))
    session=json.loads(state.read_bytes())
    require(session['hosts']==hosts and re.fullmatch('[0-9a-f]{20}',session['token']),'wrong session')
    remote=remote_dir(session)
    cd=volume_guard(remote)+'cd '+remote+' && '
    if not resume:
        archive=root/'inputs.tar.gz'
        bundle(site,archive)
        prepared=parallel(groups,lambda h,n:prepare_host(root,remote,h,n))
        reports={n:prepared[h] for n,h in hosts.items()}
        bench.write(root/'baselines.json',reports)
        compare(reports)
        require(all(r['campaign']==inc.fingerprint(remote.split('/')[-1]) for r in reports.values()),'wrong preflight session')
        (root/'ready').touch()
    require((root/'ready').is_file(),'baseline preflight not completed')
    reports=json.loads((root/'baselines.json').read_bytes())
    compare(reports)
    epoch=session.get('epoch',0)
    if not epoch:
        for name,host in hosts.items():
            require(reports[name]['members']==groups[host],'assignment changed since preflight')
    def worker(host,names):
        pending=[]
        for n in names:
            if (root/n).exists():
                require(verify_member(root/n,n)['fleet']==dict(reports[n],policy=fleet.POLICY),'different host preflight')
            else:
                pending.append(n)
        if not pending:
            return
        run='RESP_EPOCH='+str(epoch)+' python3 -B tool/fleetctl.py host-run '+','.join(names)
        if not resume or restart:
            ssh(host,cd+'(umask 077; rm -f hold paused failed done; nohup sh -c "if '+run+
                r'; then touch done; elif [ \$? = 75 ]; then touch paused; else touch failed; fi" >>campaign.log 2>&1 </dev/null & echo $! >campaign.pid)')
        failures=0
        while True:
            if (root/'handoff').exists() or json.loads(state.read_bytes())!=session:
                return
            try:
                checks=' '.join('if test -f output/'+n+'/verified; then echo '+n+'; fi;' for n in pending)
                status=ssh(host,cd+'('+checks+' if test -f done; then echo done; elif test -f failed; then echo failed; elif test -s campaign.pid && kill -0 "$(cat campaign.pid)" 2>/dev/null; then echo running; else echo stopped; fi)',
                           capture_output=True,text=True,timeout=45).stdout.strip()
                failures=0
            except (subprocess.CalledProcessError,subprocess.TimeoutExpired):
                failures+=1
                if failures>=5:
                    raise
                time.sleep(15)
                continue
            *completed,worker_state=status.split()
            for name in pending.copy():
                if name in completed or worker_state=='done':
                    download(name,host)
                    pending.remove(name)
            if not pending:
                return
            require(worker_state=='running',','.join(pending)+': inspect '+remote+'/campaign.log')
            time.sleep(20)

    def download(name,host):
        target=root/name
        expected=dict(reports[name],policy=fleet.POLICY)
        with tempfile.TemporaryDirectory(dir=root) as temp:
            path=Path(temp)/'output.tar.gz'
            with path.open('wb') as stream:
                ssh(host,cd+'cd output/'+name+' && test ! -e INCOMPLETE && tar -czf - raw increment selection.json',stdout=stream)
            with tarfile.open(path) as tar:
                for member in tar:
                    require(member.isfile() or member.isdir(),'unexpected archive entry')
                    tar.extract(member,temp,filter='data')
            require(verify_member(Path(temp),name)['fleet']==expected,'different host preflight')
            path.unlink()
            Path(temp).rename(target)
        print(name,'verified locally',flush=True)
    parallel(groups,worker)
    if not (root/'handoff').exists() and json.loads(state.read_bytes())==session:
        merge(site,root)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=['plan','verify-copy','inspect','host-run','run','collect','merge','expand','resume','expand-plan'])
    parser.add_argument('input')
    parser.add_argument('--history',type=Path)
    parser.add_argument('--out',type=Path)
    parser.add_argument('--isolate-l3',action='store_true')
    parser.add_argument('--first',nargs='+',choices=sorted(auto.COMMANDS),help='services measured first on each host')
    parser.add_argument('--volume',help='required mount point on every worker for a new campaign')
    args=parser.parse_args()
    if args.action=='verify-copy':
        require(args.input in auto.COMMANDS,'unknown preset')
        print(checkpoint.verify_copy(Path('output')/args.input))
    elif args.action=='plan':
        print(json.dumps(assign(json.loads(Path(args.input).read_bytes())),indent=2))
    elif args.action in ('inspect','host-run'):
        names=args.input.split(',')
        require(names==sorted(set(names)) and set(names)<=auto.COMMANDS.keys(),'invalid service group')
        (inspect if args.action=='inspect' else host_run)(names)
    else:
        require(args.action=='expand-plan' or args.history is not None,'provide --history gh-pages-checkout')
        if args.action in ('expand','resume','expand-plan'):
            import scaling
            if args.action=='resume':
                args.out=Path(args.input)
            require(args.out is not None,'provide --out')
            extra=[] if args.action=='resume' else json.loads(Path(args.input).read_bytes())
            scaling.change(args.out,args.history,extra,args.action,sys.modules[__name__])
        elif args.action=='merge':
            merge(args.history,Path(args.input))
        else:
            require(args.out is not None,'provide --out')
            hosts=(json.loads((args.out/'session.json').read_bytes())['hosts'] if args.action=='collect'
                   else json.loads(Path(args.input).read_bytes()))
            coordinate(hosts,args.history,args.out,args.action=='collect',volume=args.volume,first=args.first or [],isolate_l3=args.isolate_l3)
