"""Reusable cells are complete 12-round observations, never individual fast samples."""
import hashlib
import json
import amend
import math
import re
from statistics import median, quantiles

import attest
import evidence
import datasets
import extended
import measurements
import tuning
import two_hour as timed
from measure import require
from report import observation
from suite import canonical, digest, order

ROUNDS = 12
PROOFS = ('plan.json','plan.sig','plan.tsr','signer.pem','observations.json',
          'COMPLETE.json','COMPLETE.sig','COMPLETE.tsr','tsa.crt','tsa.pem')


def fingerprint(obj):
    return hashlib.sha256(canonical(obj)).hexdigest()


def environment(machine):
    # Guest-reported available memory differs slightly between otherwise identical boots.
    env = {k:machine[k] for k in ('arch','cpu','kernel','logical','physical','packages',
                                   'quota','limit','server','client','allowed','effective')}
    return dict(env,swap=machine['before']['memory']['SwapTotal'],ram_mib=round(machine['ram']/2**20),filesystem=machine['storage']['filesystem'],
                details=machine['details'])


def tiers(maximum):
    return sorted({n for n in (1,4,8,16,maximum) if n<=maximum})


def layout(groups,quotas,domains=None):
    # One list per physical core, restricted to CPUs available to this process.
    cpus=[i for g in groups for i in g]
    require(len(groups)>=2 and all(groups) and len(set(cpus))==len(cpus),
            'need separate physical cores for client and server')
    caps=[int(q)//int(p) for q,p in (v.split() for v in quotas) if q!='max']
    budget=min([len(cpus),*caps])
    require(budget>=2,'need at least two usable logical CPUs')
    step=4 if budget<48 else 8
    target=budget//2 if budget<=16 else max(8,(3*budget//8)//step*step)

    # Prefer whole cores. Mixed SMT widths occur with restricted affinity masks.
    # Keep the first matching allocation so uniform 48-thread hosts retain their IDs.
    choices={0:()}
    for i,group in enumerate(groups):
        for used,indices in list(choices.items()):
            size=used+len(group)
            if size<=target:
                choices.setdefault(size,indices+(i,))
        if target in choices:
            break
    chosen=set(choices[max(choices)])
    if not chosen:
        chosen={min(range(len(groups)),key=lambda i:len(groups[i]))}
    def spread(part):
        return [g[j] for j in range(max(map(len,part))) for g in part if j<len(g)]
    server=spread([g for i,g in enumerate(groups) if i in chosen])[:target]
    client=spread([g for i,g in enumerate(groups) if i not in chosen])[:budget-len(server)]
    if domains is not None:
        require(len(groups)==len(domains) and all(domains),'incomplete L3 topology')
        shared={domains[i] for i in chosen}
        client=spread([g for i,g in enumerate(groups) if domains[i] not in shared] or [[]])[:budget-len(server)]
    require(len(client)>=len(server),'insufficient isolated client resources')
    return dict(server_cpus=server,client_cpus=client)


def check_distinct(cases):
    # One vote per executed workload. Compare repeated cycles independent of
    # starting position and which replies are included in the histogram.
    seen={}
    for c in cases:
        if c['family']=='extended':
            spec=extended.definition(c['op'])
            commands=[cmd for cmd,_,_ in spec['cycle']]
            workload=['cycle',sorted(cmd for cmd,_ in spec['setup']),
                      min(commands[i:]+commands[:i] for i in range(len(commands)))]
        elif c['family']=='dataset':
            workload=['dataset',c['commands'],c['distribution'],c['value_bytes'],c['seed']]
        else:
            workload=['memtier',c['args'],c['preload']]
        signature=fingerprint([c['cores'],c['threads'],c['pipeline'],c['keys'],workload])
        if signature in seen:
            raise ValueError('duplicate workload: '+seen[signature]+' / '+c['name'])
        seen[signature]=c['name']


def cases(server, client):
    threads = max(t for t in (1,2,4,8,16,32,64,128) if t<=len(client))
    base = timed.workloads(dict(server_cpus=server,client_cpus=client),levels=tiers(len(server)))
    for case in base:
        if '-c64-' in case['name']:
            case['name']=case['name'].replace('-c64-', '-c128-')
            case['threads']=threads
            case['args'][1],case['args'][3]=str(threads),str(128//threads)
    return base + extended.workloads(len(server),128)


def dataset_cases(plan):
    if 'dataset' not in plan:
        return []
    info=plan['dataset']
    require(info['sizes']==datasets.sizes(plan['machine'],info['facts']), 'incorrect dataset sizing')
    require(all(re.fullmatch('[a-f0-9]{64}', info['driver'][k]) for k in ('source','binary')),
            'invalid dataset driver')
    cases=datasets.workloads(len(plan['environment']['server']),info['sizes'])
    if 'bulk' in info:  # Earlier signed plans used the Python loader.
        require(info['bulk']==datasets.bulk_settings(plan['environment']['client']), 'wrong bulk settings')
        for case in cases:
            case['bulk']=info['bulk']
    return cases


def key(plan, name, case):
    e=plan['engines'][name]
    client = (plan['driver'] if case['family']=='extended' else plan['client_sha256'])
    if case['family']=='dataset':
        info=plan['dataset']
        client=[info['driver'],info['facts']['l3']]
    if plan.get('profile')==SCALING:
        # Only the timed driver must match byte-for-byte. The untimed setup
        # recipe, topology and paired-control policy must match as well.
        client=[SCALING,client,plan['controls'],plan['preparation']['source'],
                plan['core_groups'],plan.get('l3_domains')]
    # Legacy runs could only allocate 16+32. Preserve their exact fingerprints.
    env=plan['environment']
    if 'core_groups' in plan and (len(env['server'])>16 or len(env['client'])>32):
        env=dict(env,core_groups=plan['core_groups'])
    return fingerprint([name,e['sha256'],e['launch_sha256'],e.get('project'),env,
                        plan['contract'],plan['seed'],plan['rounds'],plan['warmup'],plan['settle'],
                        client,{k:v for k,v in case.items() if k!='name'},*tuning.identity(e,case['cores'])])


def history(folder):
    records={}
    for batch,checksum in measurements.BATCHES.items():
        base=folder/batch
        plan,_,rows=measurements.verify(base)
        machine=json.loads((base/'report/observations.json').read_bytes())['machine']
        plan['environment']=environment(machine)
        definitions={c['name']:c for c in plan['cases']}
        for row in rows:
            identity=key(plan,row['db'],definitions[row['case']])
            require(identity not in records,'duplicate historical cell')
            records[identity]=dict(row,source=checksum,status='measured')
    return records


def select(plan, records):
    check_distinct(plan['cases'])
    reuse, pending = {}, {}
    for case in plan['cases']:
        c=case['name']
        for n in sorted(plan['engines']):
            prior=records.get(key(plan,n,case))
            if prior and prior['status']=='measured':
                reuse.setdefault(c,{})[n]=prior['source']
            else:
                pending.setdefault(c,[]).append(n)
    return reuse,pending


SAMPLED='paired-aa-2-v1'


def schedule(pending,unsupported,seed,policy=None):
    """Balance blocks of up to four services. Alternate block order between rounds."""
    schedules={}
    for c,names in pending.items():
        active=[n for n in names if n not in unsupported.get(c,{})]
        blocks=[]
        for i in range(0,len(active),4):
            group=active[i:i+4]
            if policy==SAMPLED:
                square=order(group,ROUNDS,[seed,c,i])
                blocks.append([[(name,False) for name in row] for row in square])
                continue
            # Even-sized Williams designs divide 12 for two, four and six arms.
            labels=group+['AA']+(['AA2'] if len(group)%2==0 else [])
            square=order(labels,ROUNDS,[seed,c,i])
            blocks.append([[(group[0] if n=='AA' else group[1] if n=='AA2' else n,
                             n in ('AA','AA2')) for n in row] for row in square])
        if blocks:
            schedules[c]=[sum((b[r] for b in (blocks if r%2==0 else blocks[::-1])),[])
                          for r in range(ROUNDS)]
            if policy==SAMPLED:
                # Keep the formal Williams rows intact. Sample each service once per half.
                offset=int(fingerprint([seed,c])[:8],16)%6
                for j,name in enumerate(active):
                    r=(offset+j)%6
                    schedules[c][r].append((name,True))
                    schedules[c][r+6].insert(0,(name,True))
    return schedules


def windows(plan):
    by_case={c['name']:c for c in plan['cases']}
    groups=schedule(plan['pending'],plan['unsupported'],plan['seed'],plan.get('controls'))
    for r in range(ROUNDS):
        for j,(c,case) in enumerate(by_case.items()):
            if c not in groups:
                continue
            for k,(name,control) in enumerate(groups[c][r]):
                yield f'{r+1:03}-{j:03}-{k:02}',case,dict(arm=name,case=c,round=r+1,position=k+1,control=control)


SCALING = 'scaling-128-v1'


def scaling_cases(env):
    import fleet
    from copy import deepcopy
    maximum = len(env['server'])
    templates = []
    for case in cases(env['server'], env['client']):
        if case['cores'] != maximum:
            continue
        op = case['name'].split('-')[2].upper()
        if case['family'] == 'extended':
            if case['op'] not in ('HSET', 'ZADD'):
                continue
        elif op in ('GET', 'SET'):
            if case['pipeline'] != 16:
                continue
            single = deepcopy(case)
            single['pipeline'] = 1
            single['args'][single['args'].index('--pipeline') + 1] = '1'
            single['name'] = case['name'].removesuffix('-p16') + '-p1'
            templates.append(single)
        elif op not in ('MIX', 'INCR', 'MGET', 'READ95'):
            continue
        templates.append(case)
    return [dict(fleet.duration(c, 3), cores=n, name=f"cpu{n}-"+c['name'].split('-', 1)[1])
            for n in tiers(maximum) for c in templates]


def matrix(plan):
    env=plan['environment']
    if 'profile' in plan:
        require(plan['profile']==SCALING and plan.get('controls')==SAMPLED
                and 'dataset' not in plan and 'fleet' not in plan, 'invalid scaling profile')
        require('core_groups' in plan and re.fullmatch('[a-f0-9]{64}',plan.get('preparation',{}).get('source','')),
                'missing scaling topology or setup source')
        result=scaling_cases(env)
    else:
        result=cases(env['server'],env['client'])+dataset_cases(plan)
    check_distinct(result)
    if 'fleet' in plan:
        import fleet
        require(re.fullmatch('[a-f0-9]{64}',plan['fleet']['campaign']) and
                plan['fleet']['policy']==fleet.POLICY and len(plan['engines'])==1 and
                plan.get('controls')==SAMPLED and not plan.get('reuse'),'invalid fixed assignment')
        fleet.validate_baseline(plan['fleet']['baseline'])
        require(plan['fleet'].get('l3_domains')==plan.get('l3_domains'),'different L3 assignment')
        require(plan['fleet']['environment']==env and plan['fleet']['groups']==plan['core_groups']
                and plan['fleet']['client']==plan['client_sha256']
                and plan['fleet']['devices']==plan['machine']['storage']['devices'],'inconsistent fleet facts')
        result=[fleet.duration(c,3) for c in result]
    return result


def validate(plan):
    require(plan.get('controls') in (None,SAMPLED),'unexpected controls')
    env=plan['environment']
    require(environment(plan['machine'])==env,'inconsistent machine evidence')
    if len(env['server'])>16 or len(env['client'])>32:
        require('core_groups' in plan,'missing topology for expanded CPU layout')
    if 'core_groups' in plan:
        groups=plan['core_groups']
        require(len(groups)==env['physical'] and sum(map(len,groups))==env['allowed'] and
                layout(groups,env['quota'],plan.get('l3_domains'))==dict(server_cpus=env['server'],client_cpus=env['client']),
                'CPU allocation inconsistent with physical topology')
    require(plan['client_busy_limit_pct']==evidence.CLIENT_BUSY_LIMIT,'unexpected client threshold')
    require(plan['contract']=='memory' and plan['warmup']==1 and plan['settle']==.1 and
            plan['rounds']==ROUNDS and plan['seed']==2026 and plan['cases']==matrix(plan),
            'noncanonical matrix')
    require(env['server'] and env['client'] and len(set(env['server']+env['client']))==
            len(env['server'])+len(env['client']), 'overlapping CPUs')
    names=set(plan['engines'])
    for engine in plan['engines'].values():
        if 'thread_policy' in plan:
            require(plan['thread_policy']==tuning.POLICY,'unexpected tuning policy')
            tuning.validate(engine,tiers(len(env['server'])))
        require(all(re.fullmatch('[a-f0-9]{64}',engine[k]) for k in ('sha256','launch_sha256')),
                'invalid build fingerprint')
        if engine.get('origin'):
            require(engine['origin']['sha256']==engine['sha256'],'wrong artifact')
    require(names and len(names)==len({e['sha256'] for e in plan['engines'].values()}) and
            all(n.isascii() and n.isidentifier() and n not in ('AA','AA2') for n in names),
            'duplicate or invalid engines')
    definitions={c['name']:c for c in plan['cases']}
    require(set(plan['pending'])|set(plan['reuse'])==set(definitions),'missing scenario')
    for c in definitions:
        prior=set(plan['reuse'].get(c,{}))
        require(prior<=names and plan['pending'].get(c,[])==sorted(names-prior),'incomplete schedule')
    for c,missing in plan['unsupported'].items():
        require(c in plan['pending'] and definitions[c]['family']=='extended' and
                set(missing)<=set(plan['pending'][c]),'invalid unsupported record')
        commands={cmd[0] for cmd,_ in extended.probe_steps(definitions[c]['op'])}
        require(all(cmd in commands for cmd in missing.values()),'unknown unsupported command')


def summarize(plan, proofs, manifest, source):
    validate(plan)
    groups={}
    repeats={}
    last=manifest['started_ns']
    for (_,case,meta),proof in zip(windows(plan),proofs,strict=True):
        row=proof['row']
        require(last<=row['started_ns']<=row['ended_ns']<=manifest['ended_ns'],'wrong window order')
        last=row['ended_ns']
        n=meta['arm']
        result=observation(row,meta,case,plan['engines'][n],proof['measure'],proof['warmup'],warmup_limit=amend.limit(plan,row))
        for field in ('evicted_keys','rdb_saves'):
            require(row['runtime_before'].get(field)==row['runtime_after'].get(field),'eviction or snapshot')
        require(result['wall']>0,'missing timing evidence')
        if meta['control']:
            repeats.setdefault((n,case['name']),[]).append(result)
            continue
        groups.setdefault((n,case['name']),[]).append(result)
    cells={}
    for case in plan['cases']:
        c=case['name']
        for n in plan['pending'].get(c,[]):
            engine=plan['engines'][n]
            row=dict(db=n,case=c,cores=case['cores'],version=engine['version'],source=source)
            row['server_threads_selected']=tuning.setting(engine,case['cores'])
            missing=plan['unsupported'].get(c,{}).get(n)
            if missing:
                row.update(status='unsupported',missing=missing)
            else:
                results=groups[n,c]
                require([x['round'] for x in results]==list(range(1,ROUNDS+1)), 'missing observations')
                for k in ('ops_s','p50_us','p99_us','p999_us','cpu_us','Pss','server_pct','cpu_cores'):
                    row[k]=median(v[k] for v in results)
                    require(math.isfinite(row[k]) and row[k]>0,'invalid metric')
                if plan.get('controls')==SAMPLED:
                    controls=repeats[n,c]
                    require(len(controls)==2,'missing control')
                    for metric in ('ops_s','p99_us'):
                        gaps=[]
                        for repeat in controls:
                            a=results[repeat['round']-1][metric]
                            b=repeat[metric]
                            require(a>0 and b>0 and math.isfinite(a+b),'invalid control metric')
                            gaps.append(200*abs(a-b)/(a+b))
                        row['aa_'+metric+'_pct']=median(gaps)
                q=quantiles([v['ops_s'] for v in results],method='inclusive')
                row['config']=' / '.join(sorted({v['config'] for v in results}))
                samples=[v['busiest_pct'] for v in results]
                peak=max((v for v in samples if v is not None),default=None)
                row.update(status='measured',iqr_pct=100*(q[2]-q[0])/q[1],
                           busy=peak,client_samples=sum(v is not None for v in samples),
                           client_above_limit=None if peak is None else peak>evidence.CLIENT_BUSY_LIMIT,
                           client_avg=None if case['family'] in ('extended','dataset') else median(v['client_pct'] for v in results))
            cells[key(plan,n,case)]=row
    return cells


def verify_batch(folder):
    require(not (folder/'INCOMPLETE').exists(),'incomplete increment')
    m=json.loads((folder/'COMPLETE.json').read_bytes())
    plan=json.loads((folder/'plan.json').read_bytes())
    require(m['kind']=='resp-increment-v1' and digest(folder/'plan.json')==m['plan_sha256']
            and digest(folder/'observations.json')==m['observations_sha256']
            and digest(folder/'signer.pem')==plan['signer_sha256']
            and digest(folder/'plan.tsr')==m['plan_time'], 'increment changed')
    for name in ('plan.json','COMPLETE.json'):
        attest.verify_local(folder/name)
    start=attest.verify_time(folder/'plan.json')
    end=attest.verify_time(folder/'COMPLETE.json')
    require(start<=end and int(start)*10**9<=m['started_ns']<=m['ended_ns']<(int(end)+1)*10**9,
            'invalid timestamp interval')
    data=json.loads((folder/'observations.json').read_bytes())
    if 'fleet' in plan:
        import fleet
        if 'warmup_change' in data:
            plan['_change']=amend.verify(folder,plan,data['warmup_change'])
        plan['_results']=fleet.analyze(plan,data['additional'],m,data['memory'][-1]['row']['ended_ns'])
        plan['_timeline']=list(fleet.timeline(plan,data))
        plan['_stages']=fleet.stages(plan,data)
        if '_change' in plan:
            amend.boundary(plan,data)
        if 'cpu_change' in data:
            import accounting
            plan['_cpu_change']=accounting.verify(folder,plan,data['cpu_change'])
            accounting.boundary(plan,data)
        data=data['memory']
    rows=summarize(plan,data,m,digest(folder/'COMPLETE.json'))
    return plan,rows


def merge(plan,records):
    validate(plan)
    rows=[]
    for name in sorted(plan['engines']):
        for case in plan['cases']:
            c=case['name']
            row=records.get(key(plan,name,case))
            require(row is not None and row['db']==name,'missing or incompatible cell')
            ref=plan['reuse'].get(c,{}).get(name)
            require(ref is None or (row['source']==ref and row['status']=='measured'),'wrong reuse source')
            rows.append(dict(row,case=c))
    return rows


def cohort(plan,name):
    return fingerprint([key(plan,name,c) for c in plan['cases']])


def ingest(folder, records, by_source):
    # Resolve each reused cell against its signed source, even if a later batch
    # has measured the same key again.
    plan,added=verify_batch(folder)
    source=digest(folder/'COMPLETE.json')
    require(source not in by_source,'duplicate increment')
    selected=dict(added)
    for case in plan['cases']:
        for name,ref in plan['reuse'].get(case['name'],{}).items():
            identity=key(plan,name,case)
            row=by_source.get(ref,{}).get(identity)
            require(row is not None,'missing reuse evidence')
            selected[identity]=row
    cells=merge(plan,selected)
    # Index eligible signed fleet cells under the stricter scaling identity
    # without changing the original cohort or its signed case definitions.
    if 'fleet' in plan and 'preparation' in plan and plan.get('controls')==SAMPLED:
        scaling=dict(plan,profile=SCALING)
        for case in plan['cases']:
            if case['family']=='dataset':
                continue
            for name in plan['engines']:
                row=added.get(key(plan,name,case))
                if row and row['status']=='measured':
                    added[key(scaling,name,case)]=row
    by_source[source]=added
    records.update(added)
    return plan,cells


def compatible(plan,baseline):
    if 'fleet' in plan or 'fleet' in baseline:
        require('fleet' in plan and 'fleet' in baseline and
                plan.get('preparation')==baseline.get('preparation') and
                all(plan['fleet'][k]==baseline['fleet'][k] for k in ('rust','devices','policy')),
                'incompatible fixed-host plans')
    require(all(plan[k]==baseline[k] for k in ('environment','cases','client_sha256','driver')),
            'incompatible incremental cohorts')
    if 'core_groups' in plan and 'core_groups' in baseline:
        require(plan['core_groups']==baseline['core_groups'] and
                plan.get('l3_domains')==baseline.get('l3_domains'),'incompatible SMT or L3 topology')
    if any(c['family']=='dataset' for c in plan['cases']):
        a,b=plan['dataset'],baseline['dataset']
        require(a['driver']==b['driver'] and a['facts']['l3']==b['facts']['l3'],
                'incompatible dataset client or L3 topology')


def replay(src,dst):
    """Rebuild metrics from signed measurements only. Never trust an input summary."""
    import shutil
    from incremental import sources
    from bench import write
    records=history(src)
    by_source={h:records.copy() for h in measurements.BATCHES.values()}
    active=json.loads((src/'increments/active.json').read_bytes())
    latest={}
    refs=[]
    for folder in sources(src):
        require(not folder.is_symlink() and not any(p.is_symlink() for p in folder.iterdir()),
                'symlink in increment')
        require(folder.name not in refs,'duplicate increment')
        target=dst/'increments'/folder.name
        target.mkdir(parents=True)
        for f in PROOFS:
            shutil.copyfile(folder/f,target/f)
        require(digest(target/'COMPLETE.json')==folder.name,'unbound increment')
        plan,cells=ingest(target,records,by_source)
        for name in plan['engines']:
            if active.get(name)==cohort(plan,name):
                latest[name]=(plan,[r for r in cells if r['db']==name])
        refs.append(folder.name)
    require(latest and set(active)==set(latest),'missing active cohort')
    write(dst/'increments/active.json',active)
    write(dst/'increments/index.json',refs)
    baseline=next(reversed(latest.values()))[0]
    rows=[]
    for name,(plan,cells) in sorted(latest.items()):
        compatible(plan,baseline)
        rows.extend(cells)
    if (src/'ack-no').exists():
        import followup
        parent=next(r['source'] for r in rows if r['db']=='nazo')
        followup.stage(src/'ack-no',dst/'ack-no',dst/'increments'/parent)
    if 'fleet' in baseline:
        import fleet
        extra=None
        if (src.parent/'retest').exists():
            import retest
            extra={info[0]:retest.include(src.parent/folder,dst.parent,latest['nazo'][0],rows)
                   for folder,info in retest.RELEASES.items() if (src.parent/folder).exists()}
        kivi_ack=None
        if (src/'kivi-ack').exists():
            import followup
            parent=next(r['source'] for r in rows if r['db']=='kividb')
            kivi_ack=followup.release(src/'kivi-ack',dst/'kivi-ack',dst/'increments'/parent,'kividb')
        fleet.report(dst,{name:p for name,(p,_) in latest.items()},extra,kivi_ack)
    return rows


def describe(out):
    """Only show additional workloads after the signed extension has been replayed."""
    from html import escape
    from pages import replace
    from incremental import sources
    resp=out/'resp'
    folder=resp/'measurements'
    batches=list(sources(folder))
    rows=json.loads((folder/'summary.json').read_bytes())
    selected={r['source'] for r in rows}
    for batch in reversed(batches):
        plan=json.loads((batch/'plan.json').read_bytes())
        if batch.name in selected and 'dataset' in plan:
            sizes=plan['dataset']['sizes']
            if 'skipped' in sizes:
                reasons={'L3 unavailable':'无法读取 L3','L3 too small':'L3 容量过小','insufficient memory':'可用内存不足'}
                en='Dataset pairs skipped · '+sizes['skipped']
                zh='未执行数据集对照 · '+reasons[sizes['skipped']]
            else:
                detail=' / '.join(f"{sizes[k]/datasets.MIB:g} MiB" for k in ('small','large'))
                cache=f"{sizes['l3_bytes']/datasets.MIB:g} MiB"
                en=f'Small / large payload · {detail} · Server L3 {cache}'
                zh=f'小组 / 大组值载荷 · {detail} · 服务端 L3 {cache}'
            replace(resp/'workloads.html','</section>',f'<p data-en="{en}">{zh}</p></section>')
            break
    count=len({r['case'] for r in rows})
    services=len({r['db'] for r in rows})
    n=sum(r['status']=='measured' for r in rows)*ROUNDS
    evidence=''
    for batch in batches:
        plan=json.loads((batch/'plan.json').read_bytes())
        if batch.name not in selected:
            continue
        evidence+=('<article class="seal"><h3>'+escape(' / '.join(plan['engines']))+
                   ' · RFC 3161</h3><code>'+batch.name+'</code><details><summary data-en="Download evidence">'
                   '下载核验材料</summary>'+''.join(f'<a download href="measurements/increments/{batch.name}/{f}">{f}</a> '
                   for f in PROOFS)+'</details></article>')
    env=next(json.loads((b/'plan.json').read_bytes())['environment'] for b in batches if b.name in selected)
    header=escape(f"{env['cpu']} · {env['logical']} vCPU · {env['ram_mib']/1024:.1f} GiB RAM · Linux {env['kernel']}")
    header+=escape(f" · {env['physical']} physical · {env['swap']/2**30:g} GiB swap · {env['filesystem']}")
    result=resp/'results.html'
    sampled=[r for r in rows if 'aa_ops_s_pct' in r]
    if sampled:
        summary=[]
        for name in sorted({r['db'] for r in sampled}):
            subset=[r for r in sampled if r['db']==name]
            values=[median(r['aa_'+k+'_pct'] for r in subset) for k in ('ops_s','p99_us')]
            summary.append(f'<tr><th>{escape(name)}</th><td>{len(subset)}</td><td>{values[0]:.2f}%</td><td>{values[1]:.2f}%</td></tr>')
        block="""<h3 data-en="Repeatability · A/A">重复测量偏差 · A/A</h3>
<p data-en="Each service is repeated once per half for each sampled scenario. Shown are medians across scenarios of the two same-round symmetric percentage differences. Lower means more consistent. Repeats do not enter performance scores.">每项每库前后半程各复测一次。同轮两次测量之差的绝对值除以两者均值，先取两次对照的中位数，再取跨场景中位数。越低越稳定。复测不计入性能指标。</p>
<div class="wrap"><table><thead><tr><th data-en="Server">服务</th><th data-en="Cases">场景数</th><th data-en="Throughput">吞吐量</th><th>P99</th></tr></thead><tbody>"""
        replace(resp/'analysis.html','</section>',block+''.join(summary)+'</tbody></table></div></section>')
    replace(result,'AMD EPYC 9K84 · 48 vCPU · 92.31 GiB RAM · Linux 6.12',
            escape(env['cpu'].split(' Processor')[0])+f" · {env['logical']} vCPU · {env['ram_mib']/1024:.1f} GiB")
    for old,new in [('8',services),('19',count),('2,736',f'{n:,}')]:
        replace(result,'<strong>'+old+'</strong>',f'<strong>{new}</strong>')
    replace(result,'Windows incl. controls','Measured windows')
    replace(result,'窗口（含对照）','正式窗口（不含对照）')
    replace(resp/'index.html','使用同一个 memtier 客户端，逐个测量独立服务端的 RESP2 闭环请求。','按负载比较吞吐量、P99 和资源消耗。')
    replace(resp/'index.html','Measure RESP2 closed-loop requests against one server at a time with the same memtier client.',
            'Compare throughput, P99 latency and resource use by workload.')
    for old,new in [('8 servers',str(services)+' servers'),('八库实测',str(services)+' 库实测')]:
        replace(out/'index.html',old,new)
    replace(resp/'analysis.html','19 workload and vCPU combinations','shared workload and vCPU combinations')
    replace(resp/'analysis.html','19 个负载与核数组合','所有共同支持的负载与核数组合')
    seconds=next(json.loads((b/'plan.json').read_bytes())['cases'][0]['seconds'] for b in batches if b.name in selected)
    levels=' / '.join(map(str,tiers(len(env['server']))))
    threads=cases(env['server'],env['client'])[0]['threads']
    methods=resp/'methods.html'
    placement='' if (folder/'fleet.json').exists() else '<p data-en="Measurements from independent instances of the same specification.">采用同规格独立实例执行。</p>'
    methods.write_text(f"""<section data-page="methods"><h2 data-en="Methods">测试方法</h2><h3 data-en="Hardware and CPU allocation">硬件与核数分配</h3><p>{header}</p>
{placement}
<p data-en="Server / client vCPU · {len(env['server'])} / {len(env['client'])}">服务端 / 客户端 vCPU · {len(env['server'])} / {len(env['client'])}</p>
<p data-en="Server tiers (vCPU) · {levels}">服务端档位（vCPU）· {levels}</p>
<p data-en="The 128-connection memtier workloads use {threads} workers. Server and client use separate physical cores as reported by Linux.">128 连接的 memtier 负载使用 {threads} 个工作线程。服务端和客户端按 Linux 报告的物理核隔离。</p>
<h3 data-en="Timing and clients">计时与客户端</h3>
<p data-en="Each case uses 12 rounds, 1 s warmup, 0.1 s settle and {seconds} s measurement. Controls are excluded.">
每项 12 轮，预热 1 秒，间隔 0.1 秒，测量 {seconds} 秒。重复对照不进入中位数。</p>
<p data-en="Base cases use memtier. Extended cases use 128 independent RESP2 connections, one outstanding request per connection, and validate each reply. Only scored commands count toward throughput and latency. Elapsed time includes maintenance commands.">
基础场景使用 memtier。扩展场景使用 128 条独立 RESP2 连接，各连接同时仅有一个在途请求，逐条校验响应。辅助操作耗时计入总时间，不计入请求数和延迟分位数。</p>
<p data-en="Each CPU tier uses one frozen server thread setting across all scored workloads. The signed plan records calibration trials and selected counts.">每个核数档的所有正式负载共用同一套服务端线程设置。签名计划记录各次校准和选择结果。</p>
<p data-en="The CSV flags runs where the busiest client thread exceeded 95% utilization.">CSV 标记了客户端最忙线程利用率超过 95% 的场景。</p>
<p data-en="Only fully supported cases enter the composite. The source column in the CSV identifies the signed completion manifest.">
综合前沿仅使用所有服务共同支持的场景。CSV 的 source 列对应证据页的完成清单摘要。</p></section>""",encoding='utf8')
    extra='<h3 data-en="Additional workloads">新增场景</h3><div class="wrap"><table><thead><tr><th>RESP</th><th data-en="Cycle">执行顺序</th><th data-en="Scored">计入指标</th></tr></thead><tbody>'
    for op in extended.OPS:
        _,cycle,_=extended.script(op,0)
        def label(step):
            return ' '.join(str(v) if len(str(v))<24 else f'[{len(v)} B]' for v in step[0]).replace('bench-000','key')
        extra+='<tr><th>'+op+'</th><td>'+escape(' → '.join(label(s) for s in cycle))+'</td><td>'+escape(' / '.join(s[0][0] for s in cycle if s[2]))+'</td></tr>'
    replace(resp/'workloads.html','</section>', extra+'</tbody></table></div></section>')
    if (folder/'fleet.json').exists():
        import fleet
        fleet.render(resp)
        if (folder/'ack-no').exists():
            import followup
            followup.render(resp)
    if (resp/'retest').exists():
        import retest
        evidence+=retest.describe(resp)
        if (resp/'ack023').exists() and '<!-- release-comparison -->' in (resp/'analysis.html').read_text():
            replace(resp/'analysis.html','<!-- release-comparison -->',retest.comparison(rows,folder))
        evidence=evidence.replace('<h3>nazo ·','<h3>nazo-state 0.1.2 ·')
        replace(result,'data-en="Databases">数据库','data-en="Versions">参测版本')
        replace(out/'index.html',f'{services} servers','8 databases')
        replace(out/'index.html',f'{services} 库实测','8 个数据库')
        for key,version in [('nazo','0.1.2'),('nazo020','0.2.0'),('nazo022','0.2.2'),('nazo023','0.2.3'),('nazo024','0.2.4')]:
            if key in ('nazo022','nazo023','nazo024') and not (resp/('retest'+key[-3:])).exists():
                continue
            replace(resp/'analysis.html','<th>'+key+'</th>','<th>nazo-state '+version+'</th>')
    return evidence
