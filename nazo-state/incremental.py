"""Linux runner for a signed, per-service incremental matrix. Preview never launches a server."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

import checkpoint
import attest
import audit
import bench
import distribution
import evidence
import datasets
import extended
import hardware
import fleet
import increments as inc
import measurements
import pages
import prepare
import two_hour as timed
import tuning
from measure import require, window
from suite import digest


def core_groups():
    siblings={}
    for i in sorted(os.sched_getaffinity(0)):
        group=Path(f'/sys/devices/system/cpu/cpu{i}/topology/thread_siblings_list').read_text().strip()
        require(group,'missing SMT topology')
        siblings.setdefault(group,[]).append(i)
    groups=list(siblings.values())
    require(groups,'empty CPU affinity')
    return groups


def cache_domains(groups):
    if os.environ.get('RESP_ISOLATE_L3')!='1':
        return None
    result=[]
    for group in groups:
        domains={datasets.cache_bytes(i)[0] for i in group}
        require(len(domains)==1 and '' not in domains,'inconsistent L3 topology')
        result.append(domains.pop())
    return result


def resources(groups):
    for delay in (0, .2, 1, 3, 5):
        if delay:
            time.sleep(delay)
        limits=timed.quotas()
        if limits or (next(timed.cpu_groups())==Path('/sys/fs/cgroup') and
                      Path('/sys/fs/cgroup/cgroup.controllers').exists()):
            break
    else:
        raise ValueError('unknown CPU quota')
    return inc.layout(groups,limits.values(),cache_domains(groups))


def make_plan(cfg,env,driver):
    engines={}
    for name,engine in cfg['engines'].items():
        argv=engine['argv']
        checksum=digest(argv[0])
        engine['sha256']=checksum
        engines[name]=dict(project=engine['project'],sha256=checksum,
                           launch_sha256=inc.fingerprint(argv[1:]),version='sha256-'+checksum[:12])
    return dict(controls=inc.SAMPLED,engines=engines,environment=env,driver=driver,client_sha256=digest(cfg['client']),
                contract='memory',client_busy_limit_pct=evidence.CLIENT_BUSY_LIMIT,rounds=inc.ROUNDS,seed=2026,warmup=1,settle=.1,unsupported={},
                cases=inc.cases(env['server'],env['client']))


def compile_client(folder, source=extended.RUST):
    executable=folder/(source.stem+'-client'+('.exe' if os.name=='nt' else ''))
    args=['rustc','--edition=2021','-O']
    # Rust embeds source locations in panic messages. Reproduce an archived
    # build without accepting any mismatch in the resulting executable.
    root=os.environ.get('RESP_RUST_SOURCE_ROOT')
    if root:
        require(Path(root).is_absolute(), 'absolute Rust source root required')
        args.extend(['--remap-path-prefix',f'{source.parent}={root}'])
    subprocess.run([*args,str(source),'-o',str(executable)],check=True)
    return executable,dict(source=digest(source),binary=digest(executable))


def verify_runtime(cfg,plan):
    groups=core_groups()
    require(groups==plan['core_groups'] and cache_domains(groups)==plan.get('l3_domains') and resources(groups)==dict(server_cpus=cfg['server_cpus'],client_cpus=cfg['client_cpus'])
            and bench.host(cfg['client_cpus']+cfg['server_cpus'])==cfg['host'],'machine changed')
    current=hardware.collect(cfg)
    current['before']=hardware.snapshot()
    require(inc.environment(current)==plan['environment'],'resource settings changed')
    require(digest(cfg['client'])==plan['client_sha256'] and
            digest(cfg['cycle_client'])==plan['driver']['binary'],'client changed')
    if 'preparation' in plan:
        require(digest(cfg['prep_client'])==plan['preparation']['binary'] and
                digest(prepare.RUST)==plan['preparation']['source'],'preparation client changed')
    if 'dataset' in plan:
        info=plan['dataset']
        require(digest(cfg['dataset_client'])==info['driver']['binary'] and
                digest(datasets.RUST)==info['driver']['source'] and
                datasets.capture(current)['l3']==info['facts']['l3'],'dataset driver or cache changed')
    require(all(digest(e['argv'][0])==plan['engines'][n]['sha256'] for n,e in cfg['engines'].items()),
            'server binary changed')


def probe(cfg,plan,root):
    # One disposable process per engine, with disjoint fixtures for each probe.
    for name,engine in cfg['engines'].items():
        cases=[c for c in plan['cases'] if c['family']=='extended'
               and name in plan['pending'].get(c['name'],[])]
        if cases:
            folder=root/'probes'/name
            folder.mkdir(parents=True)
            missing=window(dict(cfg,probe_cases=cases),engine,cases[0],folder)
            for c,command in missing.items():
                plan['unsupported'].setdefault(c,{})[name]=command


def signed(file,private):
    require(attest.sign(file,private,True)=='verified','timestamp failed: '+file.name)


def run_steps(cfg,plan,root,placement=None):
    raw=root/'raw'
    proof=root/'increment'
    keyfile=root/'resume.pem'
    start=root/'start.json'
    if start.exists():
        private=keyfile.read_bytes()
        require(attest.openssl('pkey','-pubout',data=private)==(proof/'signer.pem').read_bytes(),
                'wrong campaign key')
        attest.verify_local(proof/'plan.json')
        stamp=attest.verify_time(proof/'plan.json')
        started=json.loads(start.read_bytes())['started_ns']
        require(int(stamp)*10**9<=started<=time.time_ns(),'invalid resumed interval')
        verify_runtime(cfg,plan)
        inc.validate(plan)
    else:
        raw.mkdir()
        proof.mkdir()
        private=attest.keys(proof)
        plan.update(signer_sha256=digest(proof/'signer.pem'),tool=bench.source())
        for n,e in plan['engines'].items():
            origin=distribution.identify(e['project'],cfg['engines'][n]['argv'][0],e['sha256'],True)
            if origin:
                e['origin']=origin
                if e['version'].startswith('sha256-'):
                    e['version']=origin['version']
        verify_runtime(cfg,plan)
        probe(cfg,plan,root)
        inc.validate(plan)
        bench.write(proof/'plan.json',plan)
        signed(proof/'plan.json',private)
        started=time.time_ns()
        if placement:
            checkpoint.write(keyfile,private)
            checkpoint.write(start,json.dumps(dict(started_ns=started)).encode())
    journal=checkpoint.Journal(root,private,placement) if placement else None
    proofs=[]
    for ident,case,meta in inc.windows(plan):
        engine=cfg['engines'][meta['arm']]
        trial=dict(cfg,server_cpus=cfg['server_cpus'][:case['cores']])
        item=yield from checkpoint.window(journal,(0,*map(int,ident.split('-'))),
                                          raw/ident,trial,engine,case,meta)
        proofs.append(item)
        print(ident,meta['arm'],case['name'],'control' if meta['control'] else 'ok',flush=True)
    if 'fleet' in plan:
        proofs=dict(memory=proofs,additional=(yield from fleet.additional(cfg,plan,raw,journal)))
    if journal:
        journal.complete_prefix()
    if 'fleet' in plan:
        if journal:
            proofs['stages']=journal.stages
        yield (4,0,0,0)  # No hashing or signing while another service is measuring.
    ended=time.time_ns()
    verify_runtime(cfg,plan)
    require(plan['tool']==bench.source() and digest(extended.RUST)==plan['driver']['source'],'tool changed')
    if journal:
        for path in (raw/'SHA256.json',proof/'observations.json',proof/'COMPLETE.json'):
            path.unlink(missing_ok=True)
    bench.write(raw/'SHA256.json',bench.inventory(raw))
    bench.write(proof/'observations.json',proofs)
    manifest=dict(kind='resp-increment-v1',after=hardware.snapshot(),started_ns=started,ended_ns=ended,
                  plan_sha256=digest(proof/'plan.json'),plan_time=digest(proof/'plan.tsr'),
                  observations_sha256=digest(proof/'observations.json'),raw_sha256=digest(raw/'SHA256.json'))
    if 'fleet' in plan:
        fleet.analyze(plan,proofs['additional'],manifest,proofs['memory'][-1]['row']['ended_ns'])
        inc.summarize(plan,proofs['memory'],manifest,'preview')
    else:
        inc.summarize(plan,proofs,manifest,'preview')
    bench.write(proof/'COMPLETE.json',manifest)
    signed(proof/'COMPLETE.json',private)
    return proof


def find_site(path,folder):
    if path:
        src=path.resolve()
        if src.name=='measurements':
            src=src.parent.parent
    else:
        src=folder/'pages'
        subprocess.run(['git','clone','--quiet','--depth=1','--branch','gh-pages','--single-branch',
                        'https://github.com/nazozero/benchmarks.git',str(src)],check=True)
    require((src/'resp/measurements').is_dir(),'need the gh-pages evidence checkout')
    return src


def sources(folder):
    root=folder/'increments'
    if (root/'index.json').exists():
        for h in json.loads((root/'index.json').read_bytes()):
            require(len(h)==64 and all(x in '0123456789abcdef' for x in h),'invalid increment reference')
            require(digest(root/h/'COMPLETE.json')==h,'unbound batch')
            yield root/h


def assemble(site,root,inputs,plan,active=None):
    """Only copy whitelisted evidence into a new site. Never modify an input checkout."""
    stage=root/'stage'
    stage.mkdir()
    for file in [*pages.ARCHIVE,*pages.STATIC]:
        dst=stage/file
        dst.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(site/file,dst)
    src=site/'resp/measurements'
    dst=stage/'resp/measurements'
    for b in measurements.BATCHES:
        shutil.copytree(src/b,dst/b)
    refs=[]
    for batch in inputs:
        checksum=digest(batch/'COMPLETE.json')
        if checksum in refs:
            continue
        refs.append(checksum)
        directory=dst/'increments'/checksum
        directory.mkdir(parents=True)
        for file in inc.PROOFS:
            shutil.copyfile(batch/file,directory/file)
    if refs:
        bench.write(dst/'increments/index.json',refs)
        bench.write(dst/'increments/active.json',active or {n:inc.cohort(plan,n) for n in plan['engines']})
    pages.build(stage,root/'site')


def restore_tuning(plan,cfg,plans):
    pending=[]
    for name,e in plan['engines'].items():
        project=tuning.kind(cfg['engines'][name])
        if not project:
            continue
        if project=='custom':
            e['custom_threads']=True
        for prior in reversed(plans):
            old=prior['engines'].get(name,{})
            if (prior.get('thread_policy')==tuning.POLICY and 'tuning' in old
                and all(prior[k]==plan[k] for k in ('environment','client_sha256','contract'))
                and prior.get('core_groups',plan.get('core_groups'))==plan.get('core_groups')
                and all(old[k]==e[k] for k in ('launch_sha256','sha256','project'))):
                e['tuning']=old['tuning']
                break
        else:
            pending.append(name)
    return pending


def client_differences(plan, records, previous):
    # Report only cells that would match if just the timed client changed.
    differences={}
    for field in ('client_sha256','driver'):
        seen=set()
        for old in previous:
            mark=inc.fingerprint(old[field])
            if mark in seen or old[field]==plan[field]:
                continue
            seen.add(mark)
            alt=dict(plan,**{field:old[field]})
            for c in plan['cases']:
                if (c['family']=='extended')!=(field=='driver'):
                    continue
                for n in plan['pending'].get(c['name'],[]):
                    prior=records.get(inc.key(alt,n,c))
                    if prior and prior['status']=='measured':
                        differences.setdefault(n,{})[c['name']]='RESP' if field=='driver' else 'memtier'
    return differences


def select(plan,records):
    plan['reuse'],plan['pending']=inc.select(plan,records)
    for case in plan['cases']:
        for n in plan['reuse'].get(case['name'],{}):
            plan['engines'][n]['version']=records[inc.key(plan,n,case)]['version']
    inc.validate(plan)
    return {n:dict(reused=sum(n in v for v in plan['reuse'].values()),
                   pending=[c for c,v in plan['pending'].items() if n in v])
            for n in plan['engines']}


def split_services(cfg,plan,records,calibrate,archive):
    from itertools import combinations
    from statistics import mean
    # Estimate a full refresh for services whose thread settings are still unknown.
    names=sorted(plan['engines'])
    require(len(names)>=2,'two machines require at least two services')
    samples={}
    for batch in measurements.BATCHES:
        for item in json.loads((archive/batch/'report/observations.json').read_bytes())['windows']:
            r=item['row']
            if r['arm'] not in ('AA','AA2'):
                samples.setdefault(r['arm'],[]).append((r['ended_ns']-r['started_ns'])/1e9)
    _,pending=inc.select(plan,records)
    costs={}
    for n in names:
        base=mean(samples[n]) if n in samples else 4.7
        trials=sum(len(list(tuning.schedule(tuning.kind(cfg['engines'][n]),k)))
                   for k in inc.tiers(len(cfg['server_cpus']))) if n in calibrate else 0
        costs[n]=base*trials
        for c in plan['cases']:
            if n in calibrate or n in pending.get(c['name'],[]):
                # Planning allowance only. Each large window loads and verifies its own data.
                extra=6*c['keys']/1048576 if c.get('tier')=='large' else 0
                costs[n]+=(inc.ROUNDS+2)*(base+extra)
    def score(group):
        return abs(sum(costs[n] if n in group else -costs[n] for n in names))
    if len(names)<=16:
        left=set(min(combinations(names,len(names)//2),key=score))
    else:
        left=set()
        right=set()
        for n in sorted(names,key=costs.get,reverse=True):
            min((left,right),key=lambda g:(sum(costs[k] for k in g),len(g))).add(n)
    return [({n:e['project'] or e['argv'] for n,e in cfg['engines'].items() if n in group},
             round(sum(costs[n] for n in group))) for group in (left,set(names)-left)]


def verify_frozen(frozen,current,preflight):
    require(frozen['tool']==bench.source() and frozen['fleet']['campaign']==preflight['campaign'],
            'different tool or campaign')
    for k in ('environment','core_groups','cases','driver','preparation','client_sha256','seed','rounds','warmup','settle'):
        require(frozen[k]==current[k],'changed '+k)
    require(frozen['dataset']['driver']==current['dataset']['driver'] and
            frozen['dataset']['facts']['l3']==current['dataset']['facts']['l3'],'changed dataset client or L3')
    require(frozen['engines'].keys()==current['engines'].keys(),'wrong service')
    for n,e in current['engines'].items():
        require(all(frozen['engines'][n][k]==e[k] for k in ('sha256','project','launch_sha256')),
                'changed database binary or launch options')
    fleet.compare_baselines({'initial':frozen['fleet'],'current':preflight})


def execute(args,cfg,missing):
    for _ in execute_steps(args,cfg,missing):
        pass


def execute_steps(args,cfg,missing,shared=None):
    require(not missing,'missing executables: '+', '.join(missing))
    with tempfile.TemporaryDirectory() as temp:
        temp=Path(temp)
        site=find_site(args.history,temp)
        archive=site/'resp/measurements'
        records={} if shared is not None else inc.history(archive)
        inputs=[] if args.fixed else list(sources(archive))
        scaling=getattr(args,'scaling',False)
        if scaling:
            import retest
            inputs.extend(site/'resp'/name for name in retest.RELEASES if (site/'resp'/name).is_dir())
        previous=list(args.previous)
        latest=(args.run.resolve().parent if args.run else Path.cwd())/'.resp-last-verified'
        if not args.fixed and not previous and latest.is_file():
            prior=latest.read_text(encoding='utf8').strip()
            if prior and Path(prior).is_dir():
                previous.append(Path(prior))
        for directory in previous:
            require((directory/'site/resp/measurements/increments/index.json').is_file(),'missing previous evidence')
            require(not (directory/'INCOMPLETE').exists(),'incomplete prior run')
            inputs.extend(sources(directory/'site/resp/measurements'))
        inputs=list({digest(p/'COMPLETE.json'):p for p in inputs}.values())
        by_source={h:records.copy() for h in measurements.BATCHES.values()}
        previous_plans=[inc.ingest(folder,records,by_source)[0] for folder in inputs]
        groups=core_groups()
        cfg.update(resources(groups),warmup=1,settle=.1)
        cfg['host']=bench.host(cfg['server_cpus']+cfg['client_cpus'])
        def client(source):
            if shared is None:
                return compile_client(temp,source)
            if source not in shared:
                shared[source]=compile_client(shared['folder'],source)
            return shared[source]
        executable,driver=client(extended.RUST)
        cfg['cycle_client']=str(executable)
        machine=hardware.collect(cfg)
        machine['before']=hardware.snapshot()
        plan=make_plan(cfg,inc.environment(machine),driver)
        plan.update(machine=machine,core_groups=groups)
        if cache_domains(groups) is not None:
            plan['l3_domains']=cache_domains(groups)
        levels=inc.tiers(len(machine['server']))
        print('Server/client vCPU:',len(machine['server']),len(machine['client']),'tiers:',levels,file=sys.stderr)
        prep,plan['preparation']=client(prepare.RUST)
        cfg.update(prep_client=str(prep),prep_cache={} if shared is None else shared.setdefault('prep_cache',{}))
        if scaling:
            plan['profile']=inc.SCALING
            plan['cases']=inc.matrix(plan)
        else:
            facts=datasets.capture(machine)
            binary,identity=client(datasets.RUST)
            cfg['dataset_client']=str(binary)
            plan['dataset']=dict(facts=facts,sizes=datasets.sizes(machine,facts),driver=identity,
                                 bulk=datasets.bulk_settings(machine['client']))
            plan['cases'].extend(inc.dataset_cases(plan))
            print('Dataset sizing (bytes):', plan['dataset']['sizes'],file=sys.stderr)
        inc.check_distinct(plan['cases'])
        if args.fixed:
            records={}
            plan['cases']=[fleet.duration(c,3) for c in plan['cases']]
            fleet.workloads(plan)
            if not args.run:
                print(json.dumps(dict(service=next(iter(plan['engines'])),tiers=levels,
                    memory_cases=len(plan['cases']),memory_seconds=3,extra_modes=fleet.MODES[1:],
                    persistence_cases=fleet.OPS,persistence_seconds=fleet.PERSIST_SECONDS,stability_seconds=fleet.STABILITY_SECONDS,
                    baseline_tools=['fio','sysbench']),indent=2))
                return
        calibrate=restore_tuning(plan,cfg,previous_plans)
        if args.split:
            parts=split_services(cfg,plan,records,calibrate,archive)
            args.split.mkdir(parents=True)
            for i,(services,seconds) in enumerate(parts,1):
                file=args.split/f'services-{i}.json'
                bench.write(file,services)
                print(file,sorted(services),'estimated window seconds',seconds)
            return
        if not args.run:
            summary=select(plan,records)
            for n in calibrate:
                summary[n]={'calibration_required':True,'candidates':{
                    k:tuning.candidates(tuning.kind(plan['engines'][n]),k)
                    for k in levels}}
            if scaling:
                for n,items in client_differences(plan,records,previous_plans).items():
                    if n not in calibrate:
                        summary[n]['client_build_mismatch']=items
            print(json.dumps(dict(services=summary,environment=plan['environment'],tiers=levels,
                                  memtier_threads=plan['cases'][0]['threads'],
                                  windows=None if calibrate else sum(1 for _ in inc.windows(plan))),indent=2))
            return
        root=args.run.resolve()
        with open('/tmp/nazo-resp-benchmark.lock','a') as lock:
            import fcntl
            if shared is None:
                fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            resuming=(shared is not None or scaling and (root/'INCOMPLETE').exists()) and (root/'start.json').exists()
            if shared is not None and root.exists() and not resuming:
                require(not (root/'raw').exists() or not any((root/'raw').iterdir()),'missing checkpoint header')
                root.rename(root.with_name(root.name+'-unstarted-'+str(time.time_ns())))
            root.mkdir(parents=True,exist_ok=resuming)
            marker=root/'INCOMPLETE'
            marker.touch()
            verify_runtime(cfg,plan)
            if args.fixed:
                preflight=json.loads(Path('preflight.json').read_bytes())
                require(preflight['environment']==plan['environment'] and
                        preflight['groups']==groups and preflight['client']==plan['client_sha256'] and
                        preflight['devices']==machine['storage']['devices'],'host changed since preflight')
                if 'slot' in preflight:
                    require(shared is not None and machine['modules']==preflight['modules'] and
                            preflight['drivers']==[driver,plan['preparation'],identity] and
                            preflight['tool']==bench.source() and all(
                                preflight['binaries'][n]==e['sha256'] for n,e in plan['engines'].items()),
                            'preflight hardware or executables changed')
                plan['fleet']=dict(preflight,policy=fleet.POLICY)
                print('Host baseline',plan['fleet']['baseline'],flush=True)
            if resuming:
                frozen=json.loads((root/'increment/plan.json').read_bytes())
                if shared is not None:
                    verify_frozen(frozen,plan,preflight)
                else:
                    attest.verify_local(root/'increment/plan.json')
                    require(frozen['tool']==bench.source() and all(frozen.get(k)==plan.get(k)
                            for k in ('profile','environment','core_groups','l3_domains','cases',
                                      'driver','preparation','client_sha256','seed','rounds','warmup','settle'))
                            and frozen['engines'].keys()==plan['engines'].keys() and
                            all(all(e[k]==plan['engines'][n][k] for k in ('project','sha256','launch_sha256'))
                                for n,e in frozen['engines'].items()),'changed scaling campaign')
                for n,e in frozen['engines'].items():
                    if 'tuning' in e:
                        cfg['engines'][n]['tuning']=e['tuning']
                plan=frozen
            else:
                tuning.calibrate(cfg,plan['engines'],root/'thread-calibration',window,levels=levels)
                plan['thread_policy']=tuning.POLICY
                summary=select(plan,records)
                print(json.dumps(dict(services=summary,windows=sum(1 for _ in inc.windows(plan)))),flush=True)
                bench.write(root/'selection.json',summary)
            if plan['pending'] or scaling:
                placement=shared.get('placement') if shared else ('local' if scaling else None)
                proof=yield from run_steps(cfg,plan,root,placement)
                inputs.append(proof)
            if shared is not None:
                inc.verify_batch(proof)
                marker.unlink()
                (root/'verified').touch()
                return
            assemble(site,root,inputs,plan)
            output=json.loads((root/'site/resp/measurements/summary.json').read_bytes())
            displayed={(row['db'],row['case']):row.get('source') for row in output}
            for c,saved in plan['reuse'].items():
                require(all(displayed.get((n,c))==ref for n,ref in saved.items()),'stale result selection')
            marker.unlink()
            if scaling:
                (root/'resume.pem').unlink(missing_ok=True)
            if inputs and not args.fixed:
                pointer=root/'latest.tmp'
                pointer.write_text(str(root),encoding='utf8')
                pointer.replace(latest)
            print('Verified local report:',root/'site/resp/index.html')
