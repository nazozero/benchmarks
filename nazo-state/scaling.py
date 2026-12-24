"""Move unfinished services at committed window boundaries, over SSH only."""
import json
import os
from pathlib import Path
import re
import subprocess
import time

import checkpoint
import fleet
from measure import require
from suite import canonical


def redistribute(assignment,extra,finished):
    require(isinstance(extra,list) and len(set(extra))==len(extra) and
            all(re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.@:-]*',h) for h in extra)
            and not set(extra).intersection(assignment.values()),'expected distinct new SSH destinations')
    result=assignment.copy()
    live=sorted(set(assignment)-set(finished))
    existing=sorted({assignment[n] for n in live})
    if not extra:
        return result
    require(len(existing)+len(extra)<=len(live),'more hosts than unfinished services')
    # Never move completed services. Prefer keeping existing placements on ties.
    groups={h:[n for n in live if assignment[n]==h] for h in existing+extra}
    while True:
        src=max(existing,key=lambda h:len(groups[h]))
        dst=min(extra,key=lambda h:len(groups[h]))
        if len(groups[src])-len(groups[dst])<=1:
            return result
        n=groups[src].pop()
        groups[dst].append(n)
        result[n]=dst


def check_target(old,new,name):
    fleet.compare_baselines({'source':old,'target':new})
    require(old['slot']!=new['slot'] and old['binaries'][name]==new['binaries'][name],
            'changed service binary or duplicate machine')
    for host in (old,new):
        require(host['modules'] and all(m.get('Part Number') not in (None,'Unknown','Not Specified','')
                and m.get('Size') and m.get('Type') and m.get('Speed') for m in host['modules'])
                and host['devices'] and
                all(d.get('model') and d.get('bytes') for d in host['devices']),
                'cannot verify memory modules or storage model')


def pause(api,host,remote):
    cd=api.volume_guard(remote)+'cd '+remote+' && '
    api.ssh(host,cd+'touch hold')
    deadline=time.monotonic()+3600
    while time.monotonic()<deadline:
        status=api.ssh(host,cd+'(if test -f paused || test -f failed || test -f done; then echo stopped; '
                       'elif test -s campaign.pid && kill -0 "$(cat campaign.pid)" 2>/dev/null; '
                       'then echo running; else echo stopped; fi)',capture_output=True,text=True,timeout=45)
        if status.stdout.strip()=='stopped':
            return
        time.sleep(2)
    raise ValueError('worker did not reach a safe boundary')


def transfer(api,remote,src,dst,name):
    # The campaign signing key stays in the SSH pipe and private Linux directories.
    # No keys in local archives, command arguments, reports, or the repository.
    cd=api.volume_guard(remote)+'cd '+remote+' && '
    source=cd+'test -f output/'+name+'/start.json && test ! -f output/'+name+'/verified && '+\
        'tar --exclude=".partial-*" -czf - output/'+name
    receive=cd+'umask 077 && mkdir -p output && test ! -e output/'+name+\
        ' && tmp=$(mktemp -d) && tar -xzf - -C "$tmp" && test -s "$tmp/output/'+name+'/resume.pem" && '+\
        'mv "$tmp/output/'+name+'" output/'+name
    with subprocess.Popen(['ssh','-o','BatchMode=yes','-o','ServerAliveInterval=15',src,source],
                          stdout=subprocess.PIPE) as sender:
        try:
            api.ssh(dst,receive,stdin=sender.stdout)
        finally:
            sender.stdout.close()
        require(sender.wait()==0,'source archive incomplete')
    verify=cd+'python3 -B tool/fleetctl.py verify-copy '+name
    def head(host):
        return api.ssh(host,verify,capture_output=True,text=True,timeout=900).stdout.strip()
    require(head(src)==head(dst),'checkpoint chain changed in transit')


def change(root,site,extra,action,api):
    # The OS releases the lock even if the coordinator dies during a copy.
    with (root/'scale.lock').open('a+b') as lock:
        if os.name=='nt':
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
        else:
            import fcntl
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        if action!='expand-plan':
            (root/'handoff').unlink(missing_ok=True)
        new=handoff(root,extra,action,api)
    if new:
        api.coordinate(new,site,root,True,restart=True)


def handoff(root,extra,action,api):
    state=root/'session.json'
    session=json.loads(state.read_bytes())
    old=api.assign(session['hosts'])
    require(re.fullmatch('[0-9a-f]{20}',session['token']) and (root/'ready').exists(),'invalid campaign')
    remote=api.remote_dir(session)
    finished={n for n in old if (root/n).exists()}
    for name in finished:
        api.verify_member(root/name,name)
    if action!='resume':
        require(extra,'no new destinations')
    new=redistribute(old,extra,finished)
    moved={n:h for n,h in new.items() if h!=old[n]}
    require(set(moved.values())<=set(extra),'would rebalance existing hosts')
    if action=='expand-plan':
        print(json.dumps(new,indent=2))
        return
    baselines=json.loads((root/'baselines.json').read_bytes())
    groups={h:sorted(n for n in moved if new[n]==h) for h in extra}
    active={h for n,h in old.items() if n not in finished}
    require(active,'all services already verified')
    if groups:
        prepared=api.parallel(groups,lambda h,n:api.prepare_host(root,remote,h,n,staging=True))
        for name,h in moved.items():
            check_target(baselines[name],prepared[h],name)
        fleet.compare_baselines({**baselines,**{'new-'+str(i):v for i,v in enumerate(prepared.values())}})
    # No mutation of the live workers before successful destination preflight.
    barrier=root/'handoff'
    barrier.touch(exist_ok=False)
    try:
        require(json.loads(state.read_bytes())==session,'campaign moved during preflight')
        api.parallel({h:h for h in active},lambda _,h:pause(api,h,remote))
        for name,h in moved.items():
            transfer(api,remote,old[name],h,name)
        session.update(hosts=new,epoch=session.get('epoch',0)+1)
        checkpoint.write(state,canonical(session))
    finally:
        barrier.unlink()
    return new
