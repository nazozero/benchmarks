#!/usr/bin/env python3
"""Fixed-source acceptance orchestration. No unrequested benchmark or retry."""
import argparse
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import random
import re
import signal
import socket
import subprocess
import sys
import tarfile
import tomllib
import time

HERE = Path(__file__).resolve().parent
if __package__ in (None, ''):
    sys.path.insert(0, str(HERE.parent))
from correctness.features import arguments, modules, verify_files, verify_loaded

ROOT = HERE.parents[2] / 'nazo-state'
LOCK = Path('/tmp/nazo-state-round5-timing.lock')
BINS = ('acceptance-closed', 'acceptance-open', 'acceptance-observer', 'acceptance-crash')
ENGINES = ('nazo', 'kevy', 'redis', 'valkey')


def sha(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


def save(path, data, exclusive=True):
    path = Path(path)
    with path.open('x' if exclusive else 'w') as out:
        json.dump(data, out, indent=2, allow_nan=False)
        out.write('\n')


def sources():
    core = ROOT / 'crates/nazo-state'
    files = set((core / 'src').rglob('*.rs')) | set(HERE.rglob('*.rs'))
    files = {p for p in files if 'target' not in p.parts}
    files.add(HERE.parent / 'correctness/features.py')
    files |= set(HERE.glob('*.py')) | {HERE / 'Cargo.toml', HERE / 'Cargo.lock', HERE / 'versions.json', HERE / 'criteria.json'}
    files |= {p for p in [core / 'Cargo.toml', ROOT / 'Cargo.toml', ROOT / 'Cargo.lock', ROOT / 'rust-toolchain.toml'] if p.exists()}
    return {str(p.relative_to(ROOT.parent)): sha(p) for p in sorted(files)}


@contextlib.contextmanager
def lock():
    with LOCK.open('a') as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        yield


def read_optional(path):
    try:
        return Path(path).read_text()
    except OSError as error:
        return {'unavailable': str(error)}


def environment():
    before = time.monotonic_ns()
    paths = ['/proc/self/cgroup', '/proc/self/mountinfo', '/proc/stat', '/proc/cpuinfo',
             '/proc/pressure/cpu', '/proc/sys/kernel/random/boot_id', '/proc/self/status']
    data = {p: read_optional(p) for p in paths}
    # Record every namespace-visible ancestor; a namespace may still hide others.
    names = ('cpu.max', 'cpu.stat', 'cpu.stat.local', 'cpu.pressure', 'cpuset.cpus.effective',
             'cpuset.cpus.exclusive.effective', 'cpu.cfs_quota_us', 'cpu.cfs_period_us',
             'cpu.shares', 'cpuset.cpus', 'cpuset.cpu_exclusive', 'memory.max', 'memory.limit_in_bytes')
    cgroot = Path('/sys/fs/cgroup')
    dirs = {cgroot, cgroot / 'cpu', cgroot / 'cpu,cpuacct', cgroot / 'cpuset', cgroot / 'memory'}
    cgroups = data['/proc/self/cgroup']
    if isinstance(cgroups, str):
        for line in cgroups.splitlines():
            _, controllers, rel = line.split(':', 2)
            for mount in (cgroot, cgroot / controllers):
                current = mount / rel.lstrip('/')
                if current.is_dir():
                    while current.is_relative_to(mount):
                        dirs.add(current)
                        if current == mount:
                            break
                        current = current.parent
    for directory in sorted(dirs):
        for name in names:
            p = directory / name
            if p.exists():
                data[str(p)] = read_optional(p)
    cpus = sorted(os.sched_getaffinity(0))
    topology = {}
    for cpu in cpus:
        base = Path(f'/sys/devices/system/cpu/cpu{cpu}')
        topology[str(cpu)] = {str(p.relative_to(base)): read_optional(p) for p in
                             [base/'topology/core_id', base/'topology/physical_package_id',
                              base/'topology/thread_siblings_list', base/'cpufreq/scaling_governor']}
    return {'monotonic_before_ns': before, 'monotonic_after_ns': time.monotonic_ns(),
            'unix_ns': time.time_ns(), 'uname': list(os.uname()), 'affinity': cpus,
            'files': data, 'topology': topology,
            'hidden_ancestors': 'unknown', 'physical_exclusivity': 'unknown',
            'pmu': 'not collected', 'scheduler_event_chain': 'not collected'}


def command_output(argv):
    p = subprocess.run(argv, cwd=ROOT, capture_output=True, text=True, check=True)
    return p.stdout.strip()


def dependencies(cargo, offline):
    argv=[cargo,'metadata','--locked','--format-version','1','--manifest-path',str(HERE/'Cargo.toml')]
    if offline:argv.append('--offline')
    metadata=json.loads(command_output(argv))
    locked={(p['name'],p['version']):p for p in tomllib.loads((HERE/'Cargo.lock').read_text())['package']}
    receipts={}
    for package in metadata['packages']:
        if not str(package.get('source') or '').startswith('registry+'):
            continue
        base=Path(package['manifest_path']).parent
        expected=locked[(package['name'],package['version'])]['checksum']
        archive=base.parents[2]/'cache'/base.parent.name/(base.name+'.crate')
        if sha(archive)!=expected:raise RuntimeError('registry crate checksum mismatch: '+base.name)
        files={}
        with tarfile.open(archive,'r:gz') as source:
            for member in source:
                if not member.isfile():continue
                relative=Path(member.name).relative_to(base.name)
                digest=hashlib.sha256(source.extractfile(member).read()).hexdigest()
                if sha(base/relative)!=digest:raise RuntimeError('modified registry source: '+str(base/relative))
                files[str(relative)]=digest
        actual={str(x.relative_to(base)) for x in base.rglob('*') if x.is_file()}
        if actual-set(files)-{'.cargo-ok','.cargo-checksum.json'}:
            raise RuntimeError('untracked registry source files: '+base.name)
        receipts[base.name]={'crate_sha256':expected,'source_files':len(files),
                            'source_map_sha256':hashlib.sha256(json.dumps(files,sort_keys=True).encode()).hexdigest()}
    return receipts


def build(args):
    target = args.target_dir.resolve()
    target.mkdir(parents=True, exist_ok=True)
    allowed_cargo = {'CARGO_HOME', 'CARGO_BUILD_JOBS', 'CARGO_TERM_COLOR'}
    for key, value in os.environ.items():
        overridden = (key in {'RUSTFLAGS', 'CARGO_ENCODED_RUSTFLAGS', 'RUSTC', 'RUSTC_WRAPPER',
                              'RUSTC_WORKSPACE_WRAPPER', 'RUSTDOC', 'RUSTDOCFLAGS',
                              'RUSTUP_TOOLCHAIN', 'RUSTC_BOOTSTRAP'}
                      or (key.startswith('CARGO_') and key not in allowed_cargo))
        if overridden and value:
            raise RuntimeError(f'{key} must be unset for the fixed build')
    config_paths = [parent/'.cargo'/name for parent in [ROOT, *ROOT.parents]
                    for name in ['config', 'config.toml']]
    cargo_home = Path(os.environ.get('CARGO_HOME', str(Path.home()/'.cargo')))
    config_paths += [cargo_home/name for name in ['config', 'config.toml']]
    for config in config_paths:
        if config.exists():
            raise RuntimeError(f'Cargo configuration override is not accepted: {config}')
    with lock():
        identity = command_output(['rustc', '+1.100.0', '-vV'])
        if '\nrelease: 1.100.0\n' not in '\n' + identity + '\n':
            raise RuntimeError('exact Rust 1.100.0 required')
        actual_rustc = command_output(['rustup', 'which', '--toolchain', '1.100.0', 'rustc'])
        actual_cargo = command_output(['rustup', 'which', '--toolchain', '1.100.0', 'cargo'])
        before = sources()
        registry_before = dependencies(actual_cargo, args.offline)
        argv = [actual_cargo, 'build', '--release', '--locked', '--manifest-path',
                str(HERE/'Cargo.toml'), '--target-dir', str(target)]
        if args.offline:
            argv.append('--offline')
        log = target/'acceptance-build.log'
        with log.open('w') as out:
            env=os.environ.copy();env['RUSTC']=actual_rustc
            p = subprocess.run(argv, cwd=ROOT, env=env, stdout=out, stderr=subprocess.STDOUT)
        if p.returncode:
            raise RuntimeError(f'build failed; retained {log}')
        if sources() != before or dependencies(actual_cargo, args.offline) != registry_before:
            raise RuntimeError('inputs changed during build')
        receipt = {'schema': 'acceptance-build-v1', 'rustc': identity,
                   'cargo': command_output(['cargo', '+1.100.0', '-V']), 'argv': argv,
                   'actual_rustc': {'path': actual_rustc, 'sha256': sha(actual_rustc)},
                   'actual_cargo': {'path': actual_cargo, 'sha256': sha(actual_cargo)},
                   'cargo_configuration': 'none; ancestor and CARGO_HOME paths checked',
                   'sources': before, 'registry': registry_before, 'git_head': command_output(['git', '-C', str(ROOT), 'rev-parse', 'HEAD']),
                   'git_status': command_output(['git', '-C', str(ROOT), 'status', '--porcelain']),
                   'binaries': {name: {'path': str(target/'release'/name), 'sha256': sha(target/'release'/name)} for name in BINS}}
        save(target/'acceptance-build.json', receipt, False)
    print(target/'acceptance-build.json')


def check_binding(plan, source_check=True):
    if source_check and sources() != plan['build']['sources']:
        raise RuntimeError('source inputs differ from frozen build receipt')
    for info in [*plan['build']['binaries'].values(), *plan['servers'].values()]:
        verify_files(info.get('modules', {}))
        if sha(info['path']) != info['sha256']:
            raise RuntimeError(f'changed executable: {info["path"]}')


def compact_cases():
    # Keep threads, dataset size and operation mix independently identifiable.
    for workers in (1, 2, 4):
        for work in ('read', 'miss', 'changing_write', 'mixed20', 'mixed50',
                     'ttl_read', 'churn', 'tx2'):
            yield work, workers, 64, 65536
    for size in (4096, 16384, 524288):
        for work in ('read', 'changing_write', 'churn'):
            yield work, 4, size, (64 << 20) // size
    for work in ('read', 'mixed20', 'tx2'):
        yield work, 4, 64, 16


def rows_for(suite, reps=5):
    rows = []
    def add(rep, engine, work, workers=4, mode='throughput', **extra):
        rows.append(dict(suite=suite, rep=rep, engine=engine, work=work, workers=workers,
                         pass_name=mode, keys=65536, payload=64, shards=256, pipeline=1,
                         io_threads=1, durability='memory', seconds=5, warmup=1,
                         rate=15000, seed=0x42F10000+rep, **extra))
    # One dimension per supplemental panel, with default settings retained.
    for rep in range(1 if suite in ['smoke','observer-smoke'] else reps):
        if suite == 'compact':
            for engine in ('nazo', 'kevy'):
                for work, workers, size, keys in compact_cases():
                    for phase in ('throughput', 'sampled'):
                        add(rep, engine, work, workers, phase)
                        rows[-1].update(payload=size, keys=keys, warmup=0.5, seconds=1.5)
        elif suite in ('core', 'smoke'):
            for e in ENGINES:
                for work in ('read', 'miss', 'changing_write', 'mixed20', 'mixed50', 'ttl_read', 'churn', 'tx2'):
                    for workers in ((1, 4) if suite == 'core' else (1,)):
                        for phase in (('throughput', 'sampled') if suite == 'core' else ('verify',)):
                            add(rep, e, work, workers, phase)
        elif suite == 'size':
            for e in ENGINES:
                for work in ('read', 'changing_write', 'mixed50'):
                    for phase in ('throughput', 'sampled'):
                        add(rep,e,work,4,phase)
                        rows[-1].update(payload=4096)
        elif suite == 'tuning':
            for e in ('nazo', 'kevy'):
                for work, shards in (('read',64),('read',1024),('tx2',1),('tx2',64)):
                    for phase in ('throughput','sampled'):
                        add(rep,e,work,4,phase);rows[-1]['shards']=shards
        elif suite == 'pipeline':
            for e in ('redis','valkey'):
                for work in ('read','write'):
                    for depth,io in ((1,4),(32,1),(32,4)):
                        for phase in ('throughput','latency'):
                            add(rep,e,work,4,phase);rows[-1].update(pipeline=depth,io_threads=io)
        elif suite == 'durable':
            for e in ENGINES:
                for workers in (1,4):
                    for payload in (64,4096):
                        for phase in ('throughput','latency'):
                            add(rep,e,'changing_write',workers,phase)
                            rows[-1].update(durability='durable',keys=1024,payload=payload,
                                            seconds=5 if phase=='throughput' else 90,warmup=1)
        elif suite == 'open':
            for e in (*ENGINES,'noop'):
                for work in ('read','mixed20','mixed50'):
                    for rate in (15000,60000):
                        add(rep,e,work,4,'open');rows[-1].update(keys=8192,seconds=10,rate=rate)
        elif suite in ['observer','observer-smoke']:
            if rep < 4:
                add(rep,'nazo+kevy','read',4,'observer')
        else:
            raise ValueError(suite)
    if suite == 'smoke':
        for e in ENGINES:
            add(0,e,'changing_write',1,'verify');rows[-1].update(durability='durable',keys=16)
        for e in (*ENGINES,'noop'):
            add(0,e,'mixed20',1,'open')
        for row in rows:
            row.update(keys=32 if row['durability']=='memory' else 16,seconds=.01,warmup=.005,rate=1000)
    rng = random.Random(0x42F1)
    if suite == 'compact':
        # Keep matched engines adjacent. Alternate first position by repetition.
        paired = {}
        for row in rows:
            cell = (row['work'], row['workers'], row['payload'], row['keys'], row['pass_name'])
            paired.setdefault((row['rep'], cell), []).append(row)
        cells = sorted({cell for _, cell in paired})
        rng.shuffle(cells)
        first = {cell: i % 2 for i, cell in enumerate(cells)}
        rows = []
        for rep in range(reps):
            rng.shuffle(cells)
            for cell in cells:
                pair = paired[rep, cell]
                rows.extend(pair[::-1] if (first[cell] + rep) % 2 else pair)
    else:
        rng.shuffle(rows)
    for index,row in enumerate(rows):
        row['id']=f'{suite}-{index:04d}-r{row["rep"]}-{row["engine"]}-{row["work"]}-{row["pass_name"]}'
    return rows


def plan(args):
    out=args.output.resolve();out.mkdir(parents=True,exist_ok=False)
    cpus=list(map(int,args.cpus.split(',')))
    if len(cpus)!=len(set(cpus)) or not set(cpus)<=os.sched_getaffinity(0):
        raise RuntimeError('CPU map must contain unique allowed CPUs')
    if args.suite not in ['smoke','observer-smoke'] and len(cpus)<5:
        raise RuntimeError('formal panels need at least four workers plus a common housekeeping CPU')
    record=json.loads(args.build.read_text())
    specs=rows_for(args.suite,args.repetitions)
    servers={};versions=json.loads((HERE/'versions.json').read_text())
    for name in ('redis','valkey'):
        if not any(r['engine']==name for r in specs):continue
        path=getattr(args,name)
        if path is None:raise RuntimeError(f'--{name} requires the pinned server binary')
        path=path.resolve();version=command_output([str(path),'--version'])
        if not re.search(r'(?:^|\s)v='+re.escape(versions[name]['version'])+r'(?=\s|$)', version):
            raise RuntimeError(f'wrong {name} version: {version}')
        servers[name]={'path':str(path),'sha256':sha(path),'version_output':version,
                       'modules':modules(path, name, getattr(args, name+'_module_dir', None)),
                       'expected_source':versions[name],
                       'source_attestation':'version+ELF bound; operator must retain source/build receipt'}
    if servers and args.suite != 'smoke':
        if args.reference_build is None:
            raise RuntimeError('formal server panels require --reference-build from build_references.py')
        references = json.loads(args.reference_build.read_text())
        for name, info in servers.items():
            reference = references['servers'][name]
            if reference['commit'] != versions[name]['commit'] or reference['binary_sha256'] != info['sha256']:
                raise RuntimeError(f'{name} does not match the pinned clean-source build receipt')
            info['source_build_receipt'] = reference
            info['source_attestation'] = 'pinned clean clone and recorded build command'
    for row in specs:
        argv=[];run=out/'runs'/row['id'];row['directory']=str(run)
        if row['pass_name']=='open':
            argv=[record['binaries']['acceptance-open']['path'],'--engine',row['engine'],
                  '--work',row['work'],'--keys',str(row['keys']),'--shards',str(row['shards']),
                  '--workers',str(row['workers']),'--worker-cpus',','.join(map(str,cpus[:row['workers']])),
                  '--rate',str(row['rate']),'--warmup-ms',str(round(row['warmup']*1000)),
                  '--duration-ms',str(round(row['seconds']*1000)),'--value-bytes',str(row['payload']),
                  '--spin-ns','0','--maintenance-ms','0','--checkpoint-ms','0','--seed',str(row['seed'])]
            if row['engine'] in servers:argv+=['--address','127.0.0.1:{port}','--server-pid','{server_pid}']
        elif row['pass_name']=='observer':
            argv=[record['binaries']['acceptance-observer']['path'],'--keys',str(row['keys']),
                  '--shards',str(row['shards']),'--payload',str(row['payload'])]
            row['environment']={'ACCEPTANCE_BLOCK':str(row['rep']),
                                'ACCEPTANCE_CPUS':','.join(map(str,cpus[:4]))}
        else:
            argv=[record['binaries']['acceptance-closed']['path'],'--engine',row['engine'],
                  '--workload',row['work'],'--mode',row['durability'],'--pass',row['pass_name'],
                  '--threads',str(row['workers']),'--shards',str(row['shards']),'--keys',str(row['keys']),
                  '--payload',str(row['payload']),'--sample-every','16','--seconds',str(row['seconds']),
                  '--warmup',str(row['warmup']),'--seed',str(row['seed']),'--pipeline',str(row['pipeline']),
                  '--io-threads',str(row['io_threads']),'--directory',str(run/'data')]
            if row['engine'] in servers:
                server=servers[row['engine']]
                argv+=['--server',server['path'],*arguments(server['modules'])]
        row['argv']=['taskset','-c',','.join(map(str,cpus)),*argv]
        row['timeout_seconds']=300+row['seconds']*3
    result={'schema':'acceptance-plan-v1','suite':args.suite,'smoke_only':args.suite in ['smoke','observer-smoke'],
            'repetitions':args.repetitions,'build':record,'servers':servers,'cpus':cpus,
            'created_environment':environment(),'rows':specs,'criteria':json.loads((HERE/'criteria.json').read_text()),
            'policy':{'no_same_id_retry':True,'p999_min_population':100000,
                       'required_external_gates':['exclusive resource receipt','all quota ancestors or unknown',
                          'source/build receipt for each server','ack-crash verification for durable comparison',
                          'V independent correctness/security review'],
                       'quantiles_never_transfer_across_passes':True}}
    check_binding(result)
    save(out/'plan.json',result)
    print(json.dumps({'plan':str(out/'plan.json'),'jobs':len(specs),'measurement_seconds':sum(r['seconds'] for r in specs),
                      'status':'smoke_only' if args.suite in ['smoke','observer-smoke'] else 'pending'}))


def resp(port,*args):
    encoded=[str(x).encode() for x in args]
    request=b'*%d\r\n'%len(encoded)+b''.join(b'$%d\r\n'%len(x)+x+b'\r\n' for x in encoded)
    with socket.create_connection(('127.0.0.1',port),timeout=2) as sock:
        sock.sendall(request)
        with sock.makefile('rb') as stream:
            def read():
                line=stream.readline()
                if not line.endswith(b'\r\n'):raise RuntimeError('incomplete server response')
                kind,value=line[:1],line[1:-2]
                if kind==b'-':raise RuntimeError(value.decode())
                if kind==b'+':return value.decode()
                if kind==b':':return int(value)
                if kind==b'*':return [read() for _ in range(int(value))]
                if kind==b'$':
                    n=int(value)
                    if n<0:return None
                    payload=stream.read(n+2)
                    if len(payload)!=n+2 or payload[-2:]!=b'\r\n':raise RuntimeError('incomplete bulk')
                    return payload[:-2].decode()
                raise RuntimeError('unsupported response')
            return read()


def group_members(pgid):
    members=[]
    for path in Path('/proc').glob('[0-9]*/stat'):
        try:
            fields=path.read_text().rsplit(')',1)[1].split()
            if int(fields[2])==pgid:
                members.append({'pid':int(path.parent.name),'state':fields[0],
                                'start_ticks':int(fields[19])})
        except (OSError,ValueError,IndexError):
            continue
    return members


def stop(p):
    if p is None:return {'status':'not_started'}
    result={'owned_pgid':p.pid,'leader_exit_before_cleanup':p.poll()}
    try:
        # The harness's owned servers inherit its new process group. A dead
        # leader does not imply they are dead: clean the group even after wait().
        try:os.killpg(p.pid,signal.SIGTERM)
        except ProcessLookupError:
            result['status']='group_already_exited';return result
        until=time.monotonic()+3
        while time.monotonic()<until:
            p.poll()
            members=group_members(p.pid)
            if not any(x['state'] not in ['Z','X'] for x in members):
                result.update(status='no_live_members',remaining=members);return result
            time.sleep(.01)
        try:os.killpg(p.pid,signal.SIGKILL)
        except ProcessLookupError:pass
        try:p.wait(timeout=5)
        except subprocess.TimeoutExpired:pass
        members=group_members(p.pid)
        result.update(status='no_live_members' if not any(x['state'] not in ['Z','X'] for x in members) else 'failed',remaining=members)
    except OSError as error:
        result.update(status='failed',error=str(error))
    return result


def execute(row,plan,plan_sha):
    run=Path(row['directory']);run.mkdir(parents=True,exist_ok=False)
    save(run/'attempt.json',{'id':row['id'],'plan_sha256':plan_sha,'started_unix_ns':time.time_ns()})
    receipt={'id':row['id'],'plan_sha256':plan_sha,'row':row,'status':'failed'}
    worker=server=None;handles=[]
    try:
        check_binding(plan);receipt['before']=environment()
        argv=row['argv'][:]
        if row['pass_name']=='open' and row['engine'] in plan['servers']:
            with socket.socket() as reservation:
                reservation.bind(('127.0.0.1',0));port=reservation.getsockname()[1]
            datadir=run/'server-data';datadir.mkdir()
            log=(run/'server.log').open('xb');handles.append(log)
            server_argv=['taskset','-c',','.join(map(str,plan['cpus'])),plan['servers'][row['engine']]['path'],
                '--bind','127.0.0.1','--port',str(port),'--save','','--protected-mode','yes',
                '--daemonize','no','--appendonly','no','--io-threads','1','--maxmemory','0',
                '--maxmemory-policy','noeviction','--dir',str(datadir)]
            manifest=plan['servers'][row['engine']]['modules']
            server_argv.extend(arguments(manifest))
            receipt['server_argv']=server_argv
            server=subprocess.Popen(server_argv,stdout=log,stderr=log,start_new_session=True)
            deadline=time.monotonic()+15
            while True:
                try:
                    info=resp(port,'INFO','server')
                    if f'process_id:{server.pid}\r\n' not in info:raise RuntimeError('port does not belong to spawned server')
                    verify_loaded(server.pid, manifest)
                    receipt['server_info']=info
                    receipt['server_config']={k:resp(port,'CONFIG','GET',k)[1] for k in
                        ['appendonly','appendfsync','maxmemory','maxmemory-policy','io-threads']}
                    break
                except (OSError,RuntimeError) as error:
                    if server.poll() is not None or time.monotonic()>deadline:raise RuntimeError('server startup failed') from error
                    time.sleep(.01)
            argv=[x.replace('{port}',str(port)).replace('{server_pid}',str(server.pid)) for x in argv]
        receipt['argv']=argv;env=os.environ.copy();env.update(row.get('environment',{}))
        with (run/'stdout.jsonl').open('xb') as out,(run/'stderr.txt').open('xb') as errors:
            worker=subprocess.Popen(argv,cwd=ROOT,env=env,stdout=out,stderr=errors,start_new_session=True)
            receipt['pid']=worker.pid
            try:receipt['exit_code']=worker.wait(timeout=row['timeout_seconds'])
            except subprocess.TimeoutExpired:
                receipt['timeout']=True;stop(worker);receipt['exit_code']=worker.returncode
        receipt['after']=environment();check_binding(plan)
        if receipt['exit_code']!=0:raise RuntimeError('workload failed or timed out')
        import verify
        data=[json.loads(l) for l in (run/'stdout.jsonl').read_text().splitlines() if l.strip()]
        receipt['validation']=verify.check_output(row,data,len(plan['cpus']))
        if receipt['validation']['errors']:raise RuntimeError('output validation failed')
        receipt['status']='recorded'
    except Exception as error:
        receipt['failure']=f'{type(error).__name__}: {error}'
    finally:
        receipt['cleanup']={'worker_group':stop(worker),'server_group':stop(server)}
        if any(v['status']=='failed' for v in receipt['cleanup'].values()):
            receipt['status']='failed';receipt['failure']='owned process group cleanup failed'
        for handle in handles:handle.close()
        receipt['ended_unix_ns']=time.time_ns()
        receipt['artifacts']={str(p.relative_to(run)):sha(p) for p in sorted(run.rglob('*')) if p.is_file()}
        save(run/'receipt.json',receipt)
    return receipt


def run(args):
    manifest=args.plan.resolve();frozen=sha(manifest);data=json.loads(manifest.read_text())
    check_binding(data)
    for row in data['rows']:
        directory=Path(row['directory'])
        if directory.exists():
            receipt=directory/'receipt.json'
            if not receipt.exists():raise RuntimeError(f'incomplete attempt {row["id"]}; never retry under same ID')
            old=json.loads(receipt.read_text())
            if old['plan_sha256']!=frozen or old['status']!='recorded':raise RuntimeError(f'failed or mismatched attempt {row["id"]}; retained')
            # Do not treat altered or missing raw output as an already completed run.
            for name,digest in old['artifacts'].items():
                if sha(directory/name)!=digest:raise RuntimeError(f'changed raw artifact {row["id"]}/{name}')
            continue
        with lock():
            if sha(manifest)!=frozen:raise RuntimeError('plan changed')
            receipt=execute(row,data,frozen)
        print(json.dumps({'id':row['id'],'status':receipt['status']}),flush=True)
        if receipt['status']!='recorded':raise RuntimeError(receipt.get('failure','failed'))


def main():
    p=argparse.ArgumentParser(description=__doc__);sub=p.add_subparsers(dest='action',required=True)
    b=sub.add_parser('build');b.add_argument('--target-dir',type=Path,required=True);b.add_argument('--offline',action='store_true');b.set_defaults(call=build)
    q=sub.add_parser('plan');q.add_argument('--build',type=Path,required=True);q.add_argument('--output',type=Path,required=True)
    q.add_argument('--suite',choices=['compact','smoke','core','size','tuning','pipeline','durable','open','observer','observer-smoke'],required=True)
    q.add_argument('--cpus',required=True);q.add_argument('--redis',type=Path);q.add_argument('--valkey',type=Path)
    q.add_argument('--redis-module-dir');q.add_argument('--valkey-module-dir')
    q.add_argument('--reference-build',type=Path)
    q.add_argument('--repetitions',type=int,default=5);q.set_defaults(call=plan)
    r=sub.add_parser('run');r.add_argument('--plan',type=Path,required=True);r.set_defaults(call=run)
    args=p.parse_args()
    if getattr(args,'repetitions',5)<5:raise RuntimeError('formal plan requires at least five independent repetitions')
    args.call(args)


if __name__=='__main__':
    main()
