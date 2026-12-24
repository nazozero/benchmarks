"""One frozen worker configuration per server and CPU tier, outside scored windows."""
import json
import math
from statistics import median

from measure import require
from suite import canonical

POLICY = 'balanced-get-mix-v1'
FLAGS = {'redis':'--io-threads', 'valkey':'--io-threads', 'keydb':'--server-threads'}


def kind(engine):
    if engine.get('project') in FLAGS:
        return engine['project']
    if engine.get('custom_threads') or any('{threads}' in a for a in engine.get('argv',[])):
        return 'custom'


def candidates(project, cores):
    if cores == 1:
        return [1]
    if project == 'keydb':
        return sorted({min(n,cores) for n in (2,4,8,cores)})
    if project == 'custom':
        return sorted({1,max(1,cores//2),cores})
    # Include stock single-threaded I/O and each project's suggested spare capacity.
    spare = 1 if project=='redis' else 2
    return sorted({1,min(2,cores),min(4,cores-1),max(1,cores//2),max(1,cores-spare)})


def setting(engine,cores):
    if 'trial_threads' in engine:
        return engine['trial_threads']
    if 'tuning' in engine:
        return engine['tuning']['tiers'][str(cores)]['selected']
    return None


def arguments(engine,cores):
    argv=engine['argv'].copy()
    count=setting(engine,cores)
    project=kind(engine)
    if count is None:
        require(project!='custom','missing custom thread calibration')
        return argv
    if project=='custom':
        return [arg.replace('{threads}',str(count)) for arg in argv]
    if project=='keydb':
        argv[argv.index(FLAGS[project])+1]=str(count)
    elif count>1:
        argv.extend([FLAGS[project],str(count)])
    return argv


def identity(engine,cores):
    """Preserve the archived cell identity only for equivalent launch arguments."""
    count=setting(engine,cores)
    project=kind(engine)
    if count is None or (project=='keydb' and count==cores) or (
            project in ('redis','valkey') and count==1):
        return []
    return [project,count]


def schedule(project,cores):
    options=candidates(project,cores)
    if len(options)>1:
        for order in (options,options[::-1]):
            for workload in ('get','mix'):
                for count in order:
                    yield workload,count


def choose(project,cores,trials):
    options=candidates(project,cores)
    rates={(work,n):[] for work in ('get','mix') for n in options}
    for (work,n),r in zip(schedule(project,cores),trials,strict=True):
        require((r['workload'],r['threads'])==(work,n) and
                math.isfinite(r['ops_s']) and r['ops_s']>0,'invalid calibration trial')
        rates[work,n].append(r['ops_s'])
    if len(options)==1:
        return options[0]
    scores={n:sum(math.log(median(rates[w,n])) for w in ('get','mix')) for n in options}
    return max(options,key=lambda n:(scores[n],-n))


def validate(engine,limits):
    project=kind(engine)
    if not project:
        require('tuning' not in engine,'unexpected thread settings')
        return
    record=engine['tuning']
    require(record['policy']==POLICY and set(record['tiers'])==set(map(str,limits)),
            'incomplete thread calibration')
    for n in limits:
        row=record['tiers'][str(n)]
        require(row['selected']==choose(project,n,row['trials']),'thread selection mismatch')


def calibrate(cfg,engines,folder,window, *, levels=None):
    from two_hour import workloads,tiers
    limits=tiers(len(cfg['server_cpus'])) if levels is None else levels
    cases=workloads(cfg,levels=limits)
    for name,engine in engines.items():
        target=cfg['engines'][name]
        project=kind(target)
        if not project:
            continue
        if project=='custom':
            engine['custom_threads']=True
        if 'tuning' not in engine:
            record=dict(policy=POLICY,tiers={})
            for n in limits:
                trials=[]
                for i,(work,count) in enumerate(schedule(project,n)):
                    case=next(c for c in cases if c['cores']==n and '-kv-'+work+'-' in c['name'])
                    dest=folder/name/str(n)/str(i)
                    dest.mkdir(parents=True)
                    trial=dict(cfg,server_cpus=cfg['server_cpus'][:n])
                    receipt=window(trial,dict(target,trial_threads=count),case,dest)
                    (dest/'receipt.json').write_bytes(canonical(receipt))
                    raw=json.loads((dest/'measure.json').read_bytes())['ALL STATS']['Totals']
                    trials.append(dict(workload=work,threads=count,ops_s=raw['Ops/sec']))
                record['tiers'][str(n)]=dict(selected=choose(project,n,trials),trials=trials)
            engine['tuning']=record
        validate(engine,limits)
        target['tuning']=engine['tuning']
        print('server threads',name,{n:setting(engine,n) for n in limits},flush=True)
