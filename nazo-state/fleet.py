"""One service per host. Additional modes never enter the memory composite."""
import copy
import csv
import json
import amend
import math
import os
from pathlib import Path
import shutil
import signal
import socket
from statistics import median, quantiles
import subprocess
import tempfile
import time

import checkpoint
import audit
import bench
from correctness.wire import pack, read
import measure
from measure import require
from report import observation

POLICY='fixed-host-v2'
PERSIST_SECONDS={'everysec':8,'always':5}
STABILITY_SECONDS=300
MODES=('memory','everysec','always')
OPS=('SET','MIX','READ95','INCR','HSET','ZADD','MSET','LARGE-MIX')
BASE=('cpu_events_s','memory_mib_s','read_iops','write_iops','fsync_p50_us','fsync_p99_us')


def duration(case, seconds):
    c=copy.deepcopy(case)
    c['seconds']=seconds
    if 'args' in c:
        c['args'][c['args'].index('--test-time')+1]=str(seconds)
    return c


def workloads(plan):
    maximum=len(plan['environment']['server'])
    out={}
    for c in plan['cases']:
        if c['cores']!=maximum:
            continue
        if c['family']=='dataset':
            op='LARGE-MIX' if c['tier']=='large' and c['op']=='MIX' else None
        elif c['family']=='extended':
            op=c['op']
        elif c['family']=='counter':
            op='INCR'
        else:
            op=c['name'].split('-')[2].upper()
        if op in OPS:
            require(op not in out,'ambiguous persistent workload')
            out[op]=c
    require(set(out)==set(OPS),'full campaign requires all dataset pairs')
    return out


def engine_for(engine,mode):
    """Keep the original binary, worker selection, bind address and isolated cwd."""
    if mode=='memory':
        return engine
    require(mode in MODES,'unknown policy')
    argv=engine['argv'].copy()
    project=engine['project']
    if project in ('redis','valkey','keydb','kividb'):
        if '--appendonly' in argv:
            argv[argv.index('--appendonly')+1]='yes'
        else:
            argv.extend(['--appendonly','yes'])
        argv.extend(['--appendfsync',mode])
    elif project=='nazo':
        argv.extend(['state','--appendfsync',mode])
        if mode=='everysec':
            argv.extend(['--ack-after-write','no'])
    elif project=='kevy':
        argv.remove('--no-aof')
        argv.extend(['--config','kevy.toml'])
    elif project=='dragonfly':
        if mode=='always':
            return None
        argv.remove('--dbfilename=')
        argv.append('--aof')
    elif project=='garnet':
        argv.extend(['--aof','--recover','--aof-commit-freq','1000' if mode=='everysec' else '0'])
        if mode=='always':
            argv.append('--aof-commit-wait')
    else:
        return None
    return dict(engine,argv=argv,persistence=mode)


def configure(folder,engine):
    if engine['project']=='kevy':
        (folder/'kevy.toml').write_text('[persistence]\naof = true\nappendfsync = "'+engine['persistence']+'"\n')


def rpc(port,*cmd):
    with socket.create_connection(('127.0.0.1',port),timeout=10) as sock, sock.makefile('rb') as f:
        sock.sendall(pack(cmd))
        return read(f)


def confirm(port,engine):
    mode=engine['persistence']
    if engine['project']=='nazo' and mode=='everysec':
        require(rpc(port,'CONFIG','GET','ack-after-write')==[b'ack-after-write',b'no'],
                'wrong WAL acknowledgement policy')
    result=rpc(port,'CONFIG','GET','appendfsync')
    if isinstance(result,list) and len(result)==2 and result[1]:
        require(result[1]==mode.encode(),'appendfsync differs from request')
        return 'config'
    if engine['project']=='dragonfly':
        info=rpc(port,'INFO','persistence')
        require(isinstance(info,bytes) and b'aof_enabled:1' in info,'AOF inactive')
        return 'info'
    require(engine['project'] in ('garnet','nazo','kevy','kividb'),'cannot confirm appendfsync')
    return 'launch+recovery'


def restart_arguments(port,argv):
    # Avoid reusing a listener still in TIME_WAIT after SIGKILL. Change only
    # the loopback endpoint, leaving the working directory and policy intact.
    with socket.socket() as test:
        test.bind(('127.0.0.1',0))
        new=test.getsockname()[1]
    if new==port:
        return restart_arguments(port,argv)
    options=argv.copy()
    for i,arg in enumerate(argv):
        if i and argv[i-1]=='--port' and arg==str(port):
            options[i]=str(new)
        elif arg in (f'--port={port}',f'127.0.0.1:{port}'):
            options[i]=arg[:-len(str(port))]+str(new)
    require(options!=argv,'unrecognized recovery endpoint')
    return new,options


def recover(server,port,argv,cores,folder,log):
    # Kill only the disposable foreground process previously verified by window().
    measure.query(port,[(['SET','checkpoint','ok'],b'OK')])
    time.sleep(2.2)
    n=4096
    with socket.create_connection(('127.0.0.1',port),timeout=30) as sock,sock.makefile('rb') as f:
        for i in range(n):
            sock.sendall(pack(['SET',f'ack-{i}',i]))
            require(read(f)==b'OK','write not acknowledged')
        measure.check_owner(server,port,cores)
        server.kill()
        require(server.wait(timeout=10)==-signal.SIGKILL,'unexpected crash status')
    port,argv=restart_arguments(port,argv)
    start=time.monotonic_ns()
    restarted=measure.launch(argv,cores,folder,log)
    try:
        while True:
            require(restarted.poll() is None and time.monotonic_ns()-start<120*10**9,'restart failed')
            try:
                if rpc(port,'PING')==b'PONG':
                    break
            except (OSError,EOFError):
                pass
            time.sleep(.05)
        elapsed=time.monotonic_ns()-start
        measure.check_owner(restarted,port,cores)
        require(rpc(port,'GET','checkpoint')==b'ok','durable checkpoint unavailable')
        missing=corrupt=0
        with socket.create_connection(('127.0.0.1',port),timeout=30) as sock,sock.makefile('rb') as f:
            for i in range(n):
                sock.sendall(pack(['GET',f'ack-{i}']))
                value=read(f)
                if value is None:
                    missing+=1
                elif value!=str(i).encode():
                    corrupt+=1
        return dict(ack=n,missing=missing,corrupt=corrupt,restart_ns=elapsed)
    finally:
        measure.stop(restarted)


def baseline(disk):
    """Only regular files in a new directory on the benchmark filesystem."""
    require(shutil.disk_usage(disk).free>=16*2**30,'need at least 16 GiB free')
    def command(*argv):
        return subprocess.check_output(argv,text=True,timeout=120,env={**os.environ,'LC_ALL':'C'})
    def sysbench(kind,marker,*flags):
        output=command('sysbench',kind,'--time=5','--threads=1',*flags,'run')
        return float(output.split(marker)[1].strip().split()[0])
    result={'cpu_events_s':sysbench('cpu','events per second:'),
            'memory_mib_s':sysbench('memory','transferred (','--memory-block-size=1G','--memory-total-size=102400G')}
    with tempfile.TemporaryDirectory(dir=disk) as tmp:
        def io(rw,*flags):
            raw=command('fio','--name=baseline','--filename='+str(Path(tmp).resolve()/'fixture'),
                        '--output-format=json','--size=1G','--direct=1','--rw='+rw,'--randseed=2026',
                        '--ioengine=psync','--numjobs=1',*flags)
            job=json.loads(raw)['jobs'][0]
            require(job['error']==0,'fio failed')
            return job
        io('write','--bs=1M','--end_fsync=1')
        for op in ('read','write'):
            result[op+'_iops']=io('rand'+op,'--bs=4k','--runtime=10','--time_based')[op]['iops']
        sync=io('write','--bs=4k','--fsync=1','--runtime=10','--time_based')['sync']['lat_ns']['percentile']
        for p in (50,99):
            result[f'fsync_p{p}_us']=sync[f'{p}.000000']/1000
    validate_baseline(result)
    return result


def validate_baseline(data):
    require(set(data)==set(BASE) and all(math.isfinite(v) and v>0 for v in data.values())
            and data['fsync_p99_us']>=data['fsync_p50_us'],'invalid host baseline')


def rotation(names,key):
    phase,r,case,pos=key
    first=(phase+(r-1)//2+case+pos)%len(names)
    order=names[first:]+names[:first]
    # Reverse paired rounds so each service spends equal time in early and
    # late positions even when the service count does not divide 12.
    return order[::-1] if r%2==0 else order


def timeline(plan,data):
    import increments as inc
    def interval(key,row):
        return (key,row['started_ns'],row['ended_ns'])
    for (ident,_,_),item in zip(inc.windows(plan),data['memory'],strict=True):
        yield interval((0,*map(int,ident.split('-'))),item['row'])
    for phase,mode in enumerate(MODES,1):
        entry=data['additional'][mode]
        if mode!='memory' and 'recovery' in entry:
            yield interval((phase,0,0,0),entry['recovery'])
        if entry['status']!='ok':
            continue
        for (op,_,meta),item in zip(jobs(plan,mode),entry['windows'],strict=True):
            yield interval(job_key(mode,op,meta),item['row'])


def job_key(mode,op,meta):
    return (MODES.index(mode)+1,13 if op=='stability' else meta['round'],
            0 if op=='stability' else OPS.index(op),meta['position'])


def stages(plan,data):
    import re
    from scaling import check_target
    trace=plan['_timeline']
    name=next(iter(plan['engines']))
    source=plan['fleet']
    stages=data.get('stages',[])
    if 'slot' not in source:
        require(not stages,'unexpected stages')
        return []
    require(stages,'missing window checkpoints')
    offset=0
    epoch=-1
    for stage in stages:
        count=stage['count']
        placement=stage['placement']
        host=placement['host']
        names=placement['members']
        require(type(count) is int and count>0 and offset+count<=len(trace) and
                stage['first']==list(trace[offset][0]) and stage['last']==list(trace[offset+count-1][0]) and
                re.fullmatch('[a-f0-9]{64}',stage['head']),'invalid stage boundary')
        require(type(placement['epoch']) is int and placement['epoch']>epoch and
                name in names and sorted(set(names))==names and set(names)<=set(host['members']) and
                host['binaries'][name]==plan['engines'][name]['sha256'],'invalid stage assignment')
        if host['slot']!=source['slot']:
            check_target(source,host,name)
        else:
            require(host=={k:v for k,v in source.items() if k!='policy'},'changed host evidence')
        epoch=placement['epoch']
        offset+=count
    require(offset==len(trace),'incomplete stage coverage')
    return stages


def check_stages(plans):
    hosts={}
    runs={}
    slots={}
    groups={}
    for n,p in plans.items():
        offset=0
        require(p.get('_stages'),'mixed checkpoint protocols')
        for stage in p['_stages']:
            assignment=stage['placement']
            host=assignment['host']
            slot=host['slot']
            epoch=assignment['epoch']
            members=assignment['members']
            require(hosts.setdefault(slot,host)==host and set(members)<=plans.keys(),'invalid host membership')
            require(groups.setdefault((epoch,slot),members)==members,'conflicting host assignments')
            for member in members:
                require(slots.setdefault((epoch,member),slot)==slot,'two owners for service')
            order=runs.setdefault((epoch,slot),[])
            stop=offset+stage['count']
            first=host.get('first',[])
            later=n not in first
            wave=[member for member in members if (member not in first)==later]
            for key,start,end in p['_timeline'][offset:stop]:
                order.append(((later,key),rotation(wave,key).index(n),start,end))
            offset=stop
    compare_baselines(hosts)
    last={}
    for (_,slot),order in sorted(runs.items()):
        for _,_,start,end in sorted(order):
            require(last.get(slot,0)<=start<end,'overlap or wrong host rotation')
            last[slot]=end


def check_rotation(plans):
    if any(p.get('_stages') for p in plans.values()):
        return check_stages(plans)
    for name,p in plans.items():
        names=p['fleet'].get('members',[name])
        require(name in names and names==sorted(set(names)) and all(
            n in plans and plans[n]['fleet']==p['fleet'] for n in names),'incomplete host assignment')
        if name!=names[0] or len(names)==1:
            continue
        order=[]
        for n in names:
            for key,start,end in plans[n]['_timeline']:
                order.append((key,rotation(names,key).index(n),start,end))
        last=0
        for _,_,start,end in sorted(order):
            require(last<=start<end,'overlap or wrong host rotation')
            last=end


def compare_baselines(reports):
    first=next(iter(reports.values()))
    for name,r in reports.items():
        validate_baseline(r['baseline'])
        for k in ('modules','drivers','tool','first','l3_domains'):
            require(r.get(k)==first.get(k),f'{name}: inconsistent {k}')
        for k in ('campaign','environment','devices','client','groups','rust'):
            require(r[k]==first[k],f'{name}: inconsistent {k}')
    hosts={tuple(r.get('members',[n])):r for n,r in reports.items()}
    for k in BASE:
        middle=median(r['baseline'][k] for r in hosts.values())
        # Latency varies more than CPU. Reject large outliers before launching services.
        factor=1.25 if k in ('cpu_events_s','memory_mib_s') else 2
        for name,r in reports.items():
            require(1/factor<=r['baseline'][k]/middle<=factor,f'{name}: baseline outlier {k}')


def jobs(plan,mode):
    """One fixed service per host. Repeat one round in each half."""
    cases=workloads(plan)
    name=next(iter(plan['engines']))
    if mode!='memory':
        for r in range(1,13):
            for j,op in enumerate(OPS):
                c=duration(cases[op],PERSIST_SECONDS[mode])
                if c['name'] in plan['unsupported']:
                    continue
                for pos in range(1+int((r-1)%6==j%6)):
                    yield op,c,dict(arm=name,case=c['name'],round=r,position=pos+1,control=pos==1)
    c=duration(cases['MIX'],STABILITY_SECONDS)
    yield 'stability',c,dict(arm=name,case=c['name'],round=1,position=1,control=False)


def additional(cfg,plan,raw,journal=None,*,modes=MODES):
    name=next(iter(plan['engines']))
    results={}
    for mode in modes:
        engine=engine_for(cfg['engines'][name],mode)
        if engine is None:
            results[mode]=dict(status='unsupported')
            continue
        entry=dict(status='ok',windows=[])
        results[mode]=entry
        if mode!='memory':
            key=(MODES.index(mode)+1,0,0,0)
            def recover_once(path):
                started=time.time_ns()
                try:
                    result=measure.window(dict(cfg,recover_only=True),engine,None,path)
                except (ValueError,OSError,EOFError,subprocess.TimeoutExpired) as exc:
                    result=dict(error=type(exc).__name__)
                return dict(result,started_ns=started,ended_ns=time.time_ns())
            ident=mode+'-recovery'
            if journal:
                recovery=yield from journal.step(key,ident,recover_once)
            else:
                yield key
                (raw/ident).mkdir()
                recovery=recover_once(raw/ident)
            entry['recovery']=recovery
            if 'error' in recovery:
                entry.update(status='recovery_failed',error=recovery['error'])
                continue
        for i,(op,case,meta) in enumerate(jobs(plan,mode)):
            proof=yield from checkpoint.window(journal,job_key(mode,op,meta),raw/f'{mode}-{i:03d}',
                                               cfg,engine,case,meta)
            entry['windows'].append(proof)
            print(name,mode,op,i,flush=True)
    return results


NATIVE_WAL = {
    '9e7e7def40d6d74001e1d0f22ec6cf0f7fd49996791fef898871f073c586b768': 'v0.2.4',
    '13d38aee6facddaaa887797af0b5c17b5e27214300b9426e078675c1bc35adb2': 'v0.2.2',
    '9aa4b84998d4494c045d0b8502372754a706942e1345d73f33626f47fbaba2b7': 'v0.2.3',
    '039b44e8adfaf1c1b79825da8c20329a3b0d0b735a6d3c22c764064b26916968': 'v0.1.2',
    'f4c87cde89c6b808262859bc5aad77a0879e83c7b90dbb1aea53eeb20a9c71a8': 'v0.2.0',
}


def analyze(plan,data,manifest,last,*,modes=MODES):
    require(set(data)==set(modes),'missing fleet mode')
    name,engine=next(iter(plan['engines'].items()))
    summary={}
    for mode in modes:
        entry=data[mode]
        state=entry['status']
        if state!='ok':
            require(mode!='memory' and state in ('unsupported','recovery_failed') and
                    not entry.get('windows'),'invalid mode status')
            summary[mode]=dict(status=state)
            continue
        info=dict(status='ok',cases={})
        summary[mode]=info
        if mode!='memory':
            rec=entry['recovery']
            require(last<=rec['started_ns']<rec['ended_ns']<=manifest['ended_ns'] and
                    0<rec['restart_ns']<=rec['ended_ns']-rec['started_ns'] and
                    rec['ack']==4096 and 0<=rec['missing'] and 0<=rec['corrupt'] and
                    rec['missing']+rec['corrupt']<=rec['ack'] and
                    rec['confirmation'] in ('config','info','launch+recovery'),'bad recovery evidence')
            info['recovery']=rec
            last=rec['ended_ns']
        groups={}
        controls={}
        for (op,case,meta),proof in zip(jobs(plan,mode),entry['windows'],strict=True):
            row=proof['row']
            require(last<=row['started_ns']<row['ended_ns']<=manifest['ended_ns'],'overlapping mode window')
            last=row['ended_ns']
            result=observation(row,meta,case,engine,proof['measure'],proof['warmup'],warmup_limit=amend.limit(plan,row))
            start,end=row['runtime_before'],row['runtime_after']
            require(start.get('evicted_keys')==end.get('evicted_keys'),'evictions')
            if mode!='memory':
                require(row.get('persistence')==mode and row.get('confirmation')==rec['confirmation'],
                        'wrong persistence policy or confirmation')
                for when in ('config_before','config_after'):
                    require(row[when].get('appendonly')!='no','AOF disabled')
                if engine.get('project')=='nazo' and engine['sha256'] in NATIVE_WAL:
                    # Native WAL reports a constant Redis AOF flag even for its native WAL.
                    require(engine['version']==NATIVE_WAL[engine['sha256']] and rec['confirmation']=='config' and
                            all(row[k].get('appendonly')=='yes' for k in ('config_before','config_after'))
                            and end['write_bytes']>start['write_bytes'],'native WAL unconfirmed')
                    info['persistence_engine']='native WAL'
                else:
                    require(all(s.get('aof_enabled')!='0' for s in (start,end)),'AOF inactive')
            if meta['control']:
                controls.setdefault(op,[]).append(result)
                continue
            if op=='stability':
                series=proof['measure']['ALL STATS']['Totals']['Time-Serie']
                rates=[v['Count'] for _,v in sorted(series.items(),key=lambda x:int(x[0]))][1:-1]
                require(len(rates)>=case['seconds']-2,'incomplete steady load')
                info['stability']=dict(ops_s=result['ops_s'],p99_us=result['p99_us'],
                    first_minute=sum(rates[:60])/60,last_minute=sum(rates[-60:])/60,
                    peak_mib=result['peak_sampled_mib'])
            else:
                groups.setdefault(op,[]).append(result)
        for op,rows in groups.items():
            require(len(rows)==12,'incomplete persistent workload')
            metrics={k:median(r[k] for r in rows) for k in ('ops_s','p50_us','p99_us','cpu_cores','server_pct','Pss')}
            require(all(math.isfinite(v) and v>0 for v in metrics.values()),'invalid persistent metric')
            q=quantiles([r['ops_s'] for r in rows],method='inclusive')
            metrics.update(iqr_pct=100*(q[2]-q[0])/q[1],server_threads_selected=rows[0]['server_threads_selected'])
            for k in ('ops_s','p99_us'):
                pairs=[(rows[c['round']-1][k],c[k]) for c in controls[op]]
                metrics['aa_'+k+'_pct']=median(200*abs(a-b)/(a+b) for a,b in pairs)
            info['cases'][op]=metrics
    return summary


def report(dst,plans,extra=None,kivi_ack=None):
    check_rotation(plans)
    compare_baselines({n:p['fleet'] for n,p in plans.items()})
    first=next(iter(plans.values()))
    require(all(p.get('tool')==first.get('tool') for p in plans.values()),'different benchmark sources')
    output={}
    for name,p in plans.items():
        require('_results' in p and list(p['engines'])==[name],'missing fixed-host evidence')
        output[name]=dict(baseline=p['fleet']['baseline'],modes=p['_results'],stages=p.get('_stages',[]))
    for n,p in plans.items():
        if '_cpu_change' in p:
            output[n]['cpu_change']=p['_cpu_change']['method']
        if '_change' in p:
            output[n]['warmup_change']=p['_change']
    if extra is not None:
        # Keep both signed runs intact. Only the displayed comparison selects the matching ACK policy.
        old=output['nazo']
        old['original_everysec']=old['modes']['everysec']
        old['modes']=dict(old['modes'],everysec=json.loads((dst/'ack-no/result.json').read_bytes())['everysec'])
        output.update(extra)
        for n,p in plans.items():
            output[n]['version']=p['engines'][n]['version']
    if kivi_ack is not None:
        host=output['kividb']
        host['original_everysec']=host['modes']['everysec']
        host['modes']=dict(host['modes'],everysec=kivi_ack)
    bench.write(dst/'fleet.json',output)
    with (dst/'persistence.csv').open('w',encoding='utf8',newline='') as stream:
        writer=csv.writer(stream)
        keys=('ops_s','p50_us','p99_us','cpu_cores','Pss','aa_ops_s_pct','aa_p99_us_pct')
        writer.writerow(['service','mode','case','status',*keys,'version'])
        for name,data in output.items():
            for mode in MODES[1:]:
                detail=data['modes'][mode]
                for op in OPS:
                    values=detail.get('cases',{}).get(op,{})
                    status=detail['status'] if values or detail['status']!='ok' else 'unsupported'
                    writer.writerow([name,mode,op,status,*[values.get(k) for k in keys],data.get('version','')])


def render(resp):
    from html import escape
    from pages import replace
    replace(resp/'methods.html','</section>', '''<h3 data-en="Persistence and recovery">持久化与恢复</h3><p data-en="The 3 s windows above apply to memory mode. At the maximum CPU tier, everysec uses 8 s and always uses 5 s. Each supported scenario has 12 scored rounds and two A/A repeats. Each mode also runs a separate 5-minute MIX outside the composite.">上述 3 秒窗口用于内存模式。持久化在最高核数档测量，everysec 每窗 8 秒，always 每窗 5 秒。每项 12 轮另加两次 A/A 对照。各模式另测 5 分钟持续混合读写，不计入综合前沿。</p>
<p data-en="Services can move between matched hosts at committed window boundaries. Services on the same host take turns. CPU and memory baselines must be within a factor of 1.25 of the fleet median, storage within a factor of 2. Host differences can still affect results. Recovery measures process termination, not power loss.">各库可在完成窗口并保存检查点后迁移至同规格机器，同机服务按窗口轮换。CPU 和内存基线与组内中位数的比值须在 0.8–1.25 之间，存储须在 0.5–2 之间。机器个体差异仍可能影响结果。恢复测试模拟进程终止，不模拟断电。</p></section>''')
    root=resp/'measurements'
    hosts=json.loads((root/'fleet.json').read_bytes())
    if any('warmup_change' in h for h in hosts.values()):
        replace(resp/'methods.html','</section>', '<h3 data-en="Run notes">执行记录</h3><p data-en="Warmup requests run for 1 s. After the signed amendment, outstanding requests can drain until 3 s total (previously 1.15 s). Measurement limits are unchanged.">预热发压 1 秒。签名变更后，允许在总计 3 秒内收尾（此前为 1.15 秒）。正式计时标准不变。</p></section>')
    if any(h.get('cpu_change') for h in hosts.values()):
        replace(resp/'methods.html','</section>', '<p data-en="Following a signed accounting change, remaining persistence windows for Kevy, KeyDB, Redis and Valkey include server child processes via cgroup v2. Other windows use process CPU time.">签名计量变更后，Kevy、KeyDB、Redis 和 Valkey 后续持久化窗口通过 cgroup v2 计入服务端子进程。其余窗口使用进程 CPU 时间。</p></section>')
    initial=next(iter(hosts.values())).get('stages',[])
    if initial:
        settings=initial[0]['placement']['host']
        metadata=''
        if settings.get('l3_domains'):
            metadata+='<p data-en="Server and client occupy disjoint L3 cache domains.">服务端和客户端独占不同的 L3 缓存域。</p>'
        if settings.get('first'):
            metadata+='<p><span data-en="First group on each host">各机优先测量组</span> · '+escape(', '.join(settings['first']))+'</p>'
        replace(resp/'methods.html','</section>',metadata+'</section>')
    options={mode:[dict(values,db=n,case=op) for n,h in hosts.items()
                   for op,values in h['modes'][mode].get('cases',{}).items()] for mode in MODES[1:]}
    controls='<div class="bench-tabs" data-modes></div>'
    controls+='<span hidden data-persistent="'+escape(json.dumps(options,allow_nan=False,separators=(',',':')))+'"></span>'
    for mode in MODES[1:]:
        if not options[mode]:
            continue
        controls+=f'<div data-notice="{mode}" hidden><span>{mode} · {PERSIST_SECONDS[mode]} s</span>'
        for name,host in hosts.items():
            detail=host['modes'][mode]
            if detail['status']!='ok':
                reason=('恢复探测失败','Recovery probe failed') if detail['status']=='recovery_failed' else ('未支持','Unsupported')
                controls+=f' · {escape(name)} <span data-en="{reason[1]}">{reason[0]}</span>'
            rec=detail.get('recovery',{})
            if rec.get('missing') or rec.get('corrupt'):
                controls+=(f'<p class="bench-info">{escape(name)} · '
                           f'<span data-en="After SIGKILL: {rec["missing"]:,} missing, {rec["corrupt"]:,} corrupt out of {rec["ack"]:,} acknowledged writes.">'
                           f'强制终止进程后，{rec["ack"]:,} 条已确认写入中缺失 {rec["missing"]:,} 条，损坏 {rec["corrupt"]:,} 条。</span></p>')
        controls+='</div>'
    replace(resp/'results.html','<div class="bench-facts">',controls+'<div class="bench-facts">')
    def table(labels,rows):
        return '<div class="wrap"><table><thead><tr>'+''.join('<th>'+escape(s)+'</th>' for s in labels)+'</tr></thead><tbody>'+''.join(
            '<tr>'+''.join('<td>'+escape(f'{v:,.2f}' if isinstance(v,float) else str(v))+'</td>' for v in row)+'</tr>' for row in rows)+'</tbody></table></div>'
    html='<div data-view="stable" hidden>'
    html+='<h3 data-en="Continuous MIX · 5 minutes">持续混合读写 · 5 分钟</h3>'
    stable=[]
    recovery=[]
    for name,host in hosts.items():
        for mode,d in host['modes'].items():
            if 'stability' in d:
                s=d['stability']
                stable.append([name,mode,s['ops_s'],s['first_minute'],s['last_minute'],s['p99_us'],s['peak_mib']])
            if 'recovery' in d:
                r=d['recovery']
                recovery.append([name,mode,r['confirmation'],r['ack'],r['missing'],r['corrupt'],r['restart_ns']/1e6])
    html+=table(['Server','Mode','ops/s','First 60s','Last 60s','P99 µs','Peak MiB'],stable)
    html+='</div><div data-view="recovery" hidden>'
    html+='<h3 data-en="Process crash recovery · SIGKILL, no power cut">进程崩溃恢复 · SIGKILL，未模拟断电</h3>'
    html+=table(['Server','Mode','Evidence','ACK','Missing','Corrupt','Restart ms'],recovery)
    html+='</div><div data-view="machine" hidden>'
    html+='<h3 data-en="Host baselines">机器基线</h3>'+table(['Server',*BASE],[[n,*[h['baseline'][k] for k in BASE]] for n,h in hosts.items()])
    stages=[[n,s['placement']['epoch'],s['placement']['host']['slot'][:8],s['count'],s['head'][:12]]
            for n,h in hosts.items() for s in h['stages']]
    if stages:
        html+='<h3 data-en="Execution stages and checkpoints">执行阶段与检查点</h3>'+table(
            ['Server','Stage','Host ID','Windows + probes','Chain SHA-256 (prefix)'],stages)
    html+='<a download href="measurements/fleet.json">JSON ↓</a></div>'
    replace(resp/'results.html','<div class="links">',html+'<div class="links"><a download href="measurements/persistence.csv" data-en="Persistence CSV ↓">持久化 CSV ↓</a>')
