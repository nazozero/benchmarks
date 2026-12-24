"""One service per host. Additional modes never enter the memory composite."""
import copy
import csv
import json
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


def compare_baselines(reports):
    first=next(iter(reports.values()))
    for name,r in reports.items():
        validate_baseline(r['baseline'])
        for k in ('campaign','environment','devices','client','groups','rust'):
            require(r[k]==first[k],f'{name}: inconsistent {k}')
    for k in BASE:
        middle=median(r['baseline'][k] for r in reports.values())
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


def additional(cfg,plan,raw):
    name=next(iter(plan['engines']))
    results={}
    for mode in MODES:
        engine=engine_for(cfg['engines'][name],mode)
        if engine is None:
            results[mode]=dict(status='unsupported')
            continue
        entry=dict(status='ok',windows=[])
        results[mode]=entry
        if mode!='memory':
            path=raw/(mode+'-recovery')
            path.mkdir()
            started=time.time_ns()
            try:
                recovery=measure.window(dict(cfg,recover_only=True),engine,None,path)
            except (ValueError,OSError,EOFError,subprocess.TimeoutExpired) as exc:
                # A failed mode stays visible. Never substitute memory results.
                entry.update(status='recovery_failed',error=type(exc).__name__)
                continue
            entry['recovery']=dict(recovery,started_ns=started,ended_ns=time.time_ns())
        for i,(op,case,meta) in enumerate(jobs(plan,mode)):
            path=raw/f'{mode}-{i:03d}'
            path.mkdir()
            row=dict(meta,started_ns=time.time_ns())
            row.update(measure.window(cfg,engine,case,path))
            row['ended_ns']=time.time_ns()
            bench.write(path/'receipt.json',row)
            proof=audit.sanitize(row,*[json.loads((path/(k+'.json')).read_bytes()) for k in ('measure','warmup')])
            proof['row']['control']=meta['control']
            entry['windows'].append(proof)
            print(name,mode,op,i,flush=True)
    return results


def analyze(plan,data,manifest,last):
    require(set(data)==set(MODES),'missing fleet mode')
    name,engine=next(iter(plan['engines'].items()))
    summary={}
    for mode in MODES:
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
            result=observation(row,meta,case,engine,proof['measure'],proof['warmup'])
            start,end=row['runtime_before'],row['runtime_after']
            require(start.get('evicted_keys')==end.get('evicted_keys'),'evictions')
            if mode!='memory':
                require(row.get('persistence')==mode and row.get('confirmation')==rec['confirmation'],
                        'wrong persistence policy or confirmation')
                for when in ('config_before','config_after'):
                    require(row[when].get('appendonly')!='no','AOF disabled')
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


def report(dst,plans):
    compare_baselines({n:p['fleet'] for n,p in plans.items()})
    first=next(iter(plans.values()))
    require(all(p.get('tool')==first.get('tool') for p in plans.values()),'different benchmark sources')
    output={}
    for name,p in plans.items():
        require('_results' in p and list(p['engines'])==[name],'missing fixed-host evidence')
        output[name]=dict(baseline=p['fleet']['baseline'],modes=p['_results'])
    bench.write(dst/'fleet.json',output)
    with (dst/'persistence.csv').open('w',encoding='utf8',newline='') as stream:
        writer=csv.writer(stream)
        keys=('ops_s','p50_us','p99_us','cpu_cores','Pss','aa_ops_s_pct','aa_p99_us_pct')
        writer.writerow(['service','mode','case','status',*keys])
        for name,data in output.items():
            for mode in MODES[1:]:
                detail=data['modes'][mode]
                for op in OPS:
                    values=detail.get('cases',{}).get(op,{})
                    status=detail['status'] if values or detail['status']!='ok' else 'unsupported'
                    writer.writerow([name,mode,op,status,*[values.get(k) for k in keys]])


def render(resp):
    from html import escape
    from pages import replace
    replace(resp/'methods.html','</section>', '''<p data-en="The 3 s windows above apply to memory mode. At the maximum CPU tier, everysec uses 8 s and always uses 5 s. Each supported scenario has 12 scored rounds and two A/A repeats. Each mode also runs a separate 5-minute MIX outside the composite.">上述 3 秒窗口用于内存模式。持久化在最高核数档测量，everysec 每窗 8 秒，always 每窗 5 秒。每项 12 轮另加两次 A/A 对照。各模式另测 5 分钟持续混合读写，不计入综合前沿。</p>
<p data-en="Each service stays on its own host. CPU and memory baselines must be within a factor of 1.25 of the fleet median, storage within a factor of 2. Host differences can still affect results. Recovery measures process termination, not power loss.">每库固定使用一台同规格独立实例。CPU 和内存基线与组内中位数的比值须在 0.8–1.25 之间，存储须在 0.5–2 之间。机器个体差异仍可能影响结果。恢复测试模拟进程终止，不模拟断电。</p></section>''')
    root=resp/'measurements'
    hosts=json.loads((root/'fleet.json').read_bytes())
    options={mode:[dict(values,db=n,case=op) for n,h in hosts.items()
                   for op,values in h['modes'][mode].get('cases',{}).items()] for mode in MODES[1:]}
    controls='<label><span data-en="Mode">模式</span> <select data-mode>'
    for mode in MODES:
        if mode=='memory' or options[mode]:
            controls+=f'<option value="{mode}">{mode.title()}</option>'
    controls+='</select></label><p data-en="Counts and the main CSV cover memory runs. Each persistence chart uses only measured services for that mode. See coverage and recovery below.">顶部计数及主 CSV 对应内存模式。持久化图仅含该模式下完成测量的服务，支持范围及恢复结果见下方。</p>'
    controls+='<span hidden data-persistent="'+escape(json.dumps(options,allow_nan=False,separators=(',',':')))+'"></span>'
    replace(resp/'results.html','<div class="bench-facts">',controls+'<div class="bench-facts">')
    def table(labels,rows):
        return '<div class="wrap"><table><thead><tr>'+''.join('<th>'+escape(s)+'</th>' for s in labels)+'</tr></thead><tbody>'+''.join(
            '<tr>'+''.join('<td>'+escape(f'{v:,.2f}' if isinstance(v,float) else str(v))+'</td>' for v in row)+'</tr>' for row in rows)+'</tbody></table></div>'
    html='<h3 data-en="Persistent workloads">持久化负载</h3><a download href="measurements/persistence.csv">CSV ↓</a>'
    with (root/'persistence.csv').open(encoding='utf8') as f:
        rows=list(csv.reader(f))
    for mode in MODES[1:]:
        html+=f'<details><summary>{mode} · {PERSIST_SECONDS[mode]} s</summary>'+table(rows[0],[r for r in rows[1:] if r[1]==mode])+'</details>'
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
    html+='<h3 data-en="Process crash recovery · SIGKILL, no power cut">进程崩溃恢复 · SIGKILL，未模拟断电</h3>'
    html+=table(['Server','Mode','Evidence','ACK','Missing','Corrupt','Restart ms'],recovery)
    html+='<h3 data-en="Host baselines">机器基线</h3>'+table(['Server',*BASE],[[n,*[h['baseline'][k] for k in BASE]] for n,h in hosts.items()])
    html+='<a download href="measurements/fleet.json">JSON ↓</a>'
    replace(resp/'results.html','</section>',html+'</section>')
