"""Two-hour RESP campaign. Running this module only prints a plan."""
import hashlib
import pilot
import os
from pathlib import Path
import distribution
import re
import signal
from contextlib import contextmanager

from measure import cpu_groups, require
from suite import canonical, local, order, patterns

PROFILE = 'two-hour'
LIMIT = 7200
RESERVE = 120
MIN_ROUNDS = 10
MIN_COVERAGE = 80


def quotas():
    limits = {}
    for group in cpu_groups():
        if (group/'cpu.max').is_file():
            limits[str(group)] = (group/'cpu.max').read_text().strip()
        elif (group/'cpu.cfs_quota_us').is_file():
            q, p = [(group/f'cpu.cfs_{key}_us').read_text().strip() for key in ('quota', 'period')]
            limits[str(group)] = f'{"max" if q == "-1" else q} {p}'
    return limits


def resources(topology, limits, nodes=None):
    cores = {}
    for cpu in sorted(topology):
        cores.setdefault(topology[cpu], cpu)
    available = list(cores.values())
    # Pair nearby cores before distributing pairs across NUMA nodes. Truncate
    # only after interleaving, so a quota cannot silently select a single socket.
    if nodes and len(set(nodes.values()))>1:
        by_node = {}
        for cpu in available:
            by_node.setdefault(nodes[cpu], []).append(cpu)
        pairs = [group[i:i+2] for i in range(0,max(map(len,by_node.values()))-1,2)
                 for group in by_node.values() if i+1<len(group)]
        available = [cpu for pair in pairs for cpu in pair] + [
            group[-1] for group in by_node.values() if len(group)%2]
    for limit in limits.values():
        quota, period = limit.split()
        if quota != 'max':
            available = available[:int(quota)//int(period)]
    half = len(available)//2
    require(half >= 1, 'need separate physical cores for client and server')
    if nodes and len(set(nodes.values()))>1:
        return dict(server_cpus=available[:2*half:2],client_cpus=available[1::2]+available[2*half:])
    return dict(server_cpus=available[:half], client_cpus=available[half:])


def discover():
    topology = {i: Path(f'/sys/devices/system/cpu/cpu{i}/topology/thread_siblings_list').read_text().strip()
                for i in os.sched_getaffinity(0)}
    limits = quotas()
    require(limits or next(cpu_groups()) == Path('/sys/fs/cgroup')
            and Path('/sys/fs/cgroup/cgroup.controllers').exists(), 'unknown CPU quota')
    nodes = {i:next((p.name for p in Path(f'/sys/devices/system/cpu/cpu{i}').glob('node[0-9]*')), '')
             for i in topology}
    return resources(topology, limits, nodes)


def tiers(maximum):
    return sorted({n for n in (1, 4, 8, maximum) if n <= maximum})


def workloads(plan, *, levels=None):
    maximum = len(plan['server_cpus'])
    threads = max(t for t in (1, 2, 4, 8, 16, 32, 64) if t <= len(plan['client_cpus']))
    cases = []

    def add(row, cores):
        args = row['args']
        if args[3] != '1' or row['threads'] != 1:
            args[1], args[3] = str(threads), str(64//threads)
            row['threads'] = threads
        row.update(cores=cores, name=f"cpu{cores}-{row['name']}")
        cases.append(row)

    for n in (tiers(maximum) if levels is None else levels):
        add(local('get', 'kv', 64, 16, 64, 8192, 2), n)
        add(local('mix', 'kv', 64, 1, 256, 8192, 2), n)
    add(local('get', 'kv', 1, 1, 64, 8192, 2), maximum)
    add(local('set', 'kv', 64, 16, 64, 8192, 2), maximum)
    add(local('get', 'kv', 64, 1, 4096, 2048, 2), maximum)
    add(local('INCR __key__', 'counter', 64, 1, 13, 16, 2), maximum)
    add(local('HGET __key__ f', 'hash', 64, 1, 64, 8192, 2), maximum)
    read_mostly = local('mix', 'kv', 64, 1, 256, 8192, 2)
    read_mostly['args'][read_mostly['args'].index('--ratio')+1] = '1:19'
    read_mostly.update(name='kv-read95-256B-8192keys-c64-p1', pattern='R:R', ratio='1:19')
    add(read_mostly, maximum)
    add(local('ZSCORE __key__ f', 'zset', 64, 1, 64, 8192, 2), maximum)
    add(local('LINDEX __key__ 0', 'list', 64, 1, 64, 8192, 2), maximum)
    batch = local('MGET __key__ memtier-1 memtier-2 memtier-3', 'batch', 64, 1, 64, 8192, 2)
    batch.update(width=4, name=batch['name']+'-w4')
    add(batch, maximum)
    for row in patterns():
        if '-zipf-' in row['name'] or '-ttl-long-' in row['name']:
            row.update(keys=8192, seconds=2, name=row['name'].replace('65536keys-c4-', '8192keys-c64-'))
            for flag, value in [('--key-maximum', '8192'), ('--test-time', '2')]:
                row['args'][row['args'].index(flag)+1] = value
            add(row, maximum)
    return cases


def budget(cases, labels, rounds):
    count = len(cases)*rounds*labels
    fixed = sum(c['seconds']*10+11 for c in cases)*rounds*labels/10
    require(fixed < LIMIT-RESERVE, 'matrix exceeds two hours; select fewer services or the kv suite')
    return dict(windows=count, timed_seconds=fixed, limit_seconds=LIMIT, reserve_seconds=RESERVE,
                mean_overhead_budget_ms=int((LIMIT-RESERVE-fixed)*1000/count))


def arms(plan):
    double = plan['profile'] == PROFILE and len(plan['engines']) % 2 == 0
    return [*plan['engines'], 'AA'] + (['AA2'] if double else [])


def protocol(plan):
    names = sorted(plan['engines'])
    require(names and plan['contract'] == 'memory' and not {'AA','AA2'}.intersection(names),
            'need at least one service; AA and AA2 are reserved')
    labels = arms(plan)
    n = len(labels)
    rounds = ((MIN_ROUNDS+n-1)//n)*n
    controls = dict(control=plan.get('control', names[0]))
    require(controls['control'] in names, 'unknown control')
    if 'AA2' in labels:
        other = next(name for name in names if name != controls['control'])
        controls['control2'] = plan.get('control2', other)
        require(controls['control2'] in names and controls['control2'] != controls['control'],
                'need two distinct controls')
    else:
        require('control2' not in plan, 'odd service counts use one control')
    cases = workloads(plan)
    requested = plan.get('requested_scope',plan.get('scope','full'))
    require(requested in ('auto','full','kv'), 'unknown workload scope')
    scope = 'full' if requested == 'auto' else requested
    data = plan.get('pilot')
    if data is not None:
        require(set(data['trials']) == set(data['capabilities']) == set(names), 'pilot coverage')

    def evaluate(scope, cases):
        budget(cases,n,rounds)
        if data is not None:
            pilot.supported(scope,data['capabilities'])
            return pilot.choose(data,len(plan['client_cpus']),len(cases)*n*rounds,
                                LIMIT-RESERVE-data['elapsed']-30)

    reason = 'requested' if requested != 'auto' else 'full matrix fits'
    if scope == 'full':
        try:
            selected = evaluate(scope,cases)
        except ValueError as exc:
            if requested != 'auto':
                raise
            scope, reason = 'kv', str(exc)
    if scope == 'kv':
        cases = [c for c in cases if c['family'] == 'kv' and 'ttl' not in c]
        selected = evaluate(scope,cases)
    calibration = dict(scope_reason=reason)
    if data is not None:
        calibration['selection'] = selected
        for row in cases:
            args = row['args']
            row['seconds'] = selected['seconds']
            args[args.index('--test-time')+1] = str(row['seconds'])
            if '-c64-' in row['name']:
                row['threads'] = selected['threads']
                args[1],args[3] = str(row['threads']),str(selected['clients']//row['threads'])
                row['name'] = row['name'].replace('-c64-',f"-c{selected['clients']}-")
    estimate = budget(cases, n, rounds)
    schedule = {c['name']: order(labels, rounds, [plan['seed'], c['name']]) for c in cases}
    return dict(**controls, **calibration, min_coverage=MIN_COVERAGE, rounds=rounds, scope=scope, cases=cases, warmup=1, settle=.1,
                schedule=schedule, budget=estimate)


def binding(plan):
    return hashlib.sha256(canonical({k:v for k,v in plan.items() if k != 'review'})).hexdigest()


def check_origins(plan):
    entries = list(plan['engines'].items())
    if plan.get('client_origin'):
        entries.append(('memtier',dict(project='memtier',origin=plan['client_origin'],
                                       sha256=plan['client_sha256'],version=plan['client_origin']['version'])))
    for name, engine in entries:
        origin = engine.get('origin')
        if origin is None and plan.get('automatic'):
            continue
        require(isinstance(origin, dict), f'{name}: missing distribution source')
        repo = distribution.PROJECTS.get(engine.get('project'))
        url = origin.get('url','')
        release = origin.get('kind')=='official_binary' and url.lower().startswith(
            f'https://github.com/{repo}/releases/download/'.lower())
        attested = (origin.get('kind')=='github_attestation' and url==f'https://github.com/{repo}'
                    and origin.get('artifact')=='sha256:'+engine['sha256']+'.jsonl')
        require(repo and (release or attested)
                and re.fullmatch('sha256:[a-f0-9]{64}',origin.get('asset_digest','')),
                f'{name}: unexpected release source')
        require(origin.get('sha256') == engine['sha256'], f'{name}: executable digest mismatch')
        require(origin.get('artifact') and origin.get('version') and engine['version'] == origin['version'],
                f'{name}: incomplete release identity')


def validate(plan):
    require(plan.get('automatic') is True and plan['review'].get('status') == 'automated only',
            'two-hour requires automated evidence')
    check_origins(plan)
    if plan.get('pilot'):
        pilot.validate_contracts(plan)
    require(all(plan[k] == v for k,v in protocol(plan).items())
            and plan['review']['protocol_sha256'] == binding(plan), 'two-hour protocol mismatch')


class Deadline(BaseException):
    pass


@contextmanager
def deadline(seconds=LIMIT-RESERVE):
    def expire(*_):
        raise Deadline('INCOMPLETE: time budget exhausted')
    previous = signal.signal(signal.SIGALRM, expire)
    try:
        signal.setitimer(signal.ITIMER_REAL, seconds)
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


if __name__ == '__main__':
    layout = discover()
    cases = workloads(layout)
    print(canonical(dict(layout, tiers=tiers(len(layout['server_cpus'])),
                         cases=[c['name'] for c in cases])).decode())
