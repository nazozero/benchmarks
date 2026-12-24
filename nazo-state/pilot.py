"""Disposable capability and capacity probes. No pilot score enters a comparison."""
import hashlib
import json
import math
import socket
import time

from correctness.wire import Simple, pack, read
from measure import require, window
from suite import canonical
import evidence
import tuning

PROBES = [
    (['PING'], b'PONG'), (['DBSIZE'],0), (['SET','k','v'], b'OK'), (['GET','k'], b'v'),
    (['INCR','n'],1), (['HSET','h','f','v'],1), (['HGET','h','f'],b'v'),
    (['ZADD','z',1,'m'],1), (['ZSCORE','z','m'],b'1'),
    (['RPUSH','l','v'],1), (['LINDEX','l',0],b'v'),
    (['MGET','k','k'],[b'v',b'v']), (['SET','e','v','EX',120],b'OK'), (['PTTL','e'],None)
]


def capabilities(port):
    with socket.create_connection(('127.0.0.1',port),timeout=3) as sock, sock.makefile('rb') as f:
        sock.sendall(b''.join(pack(cmd) for cmd,_ in PROBES))
        result = {}
        for cmd,expected in PROBES:
            value = read(f)
            ok = value == expected
            if cmd[0] in ('PING','SET'):
                ok = ok and isinstance(value,Simple)
            elif isinstance(expected,bytes):
                ok = ok and type(value) is bytes
            if expected is None:
                ok = type(value) is int and 0 < value <= 120000
            elif type(expected) is int:
                ok = type(value) is int and ok
            result['SET EX' if len(cmd)==5 else cmd[0]] = ok
        return result


def semantics(port):
    # Fresh connections check visibility after acknowledgement, key isolation,
    # binary safety, overwrite and the integer response sequence.
    def exchange(commands, expected):
        with socket.create_connection(('127.0.0.1',port),timeout=3) as sock, sock.makefile('rb') as f:
            sock.sendall(b''.join(pack(cmd) for cmd in commands))
            return all(type(actual) is type(want) and actual == want
                       for actual,want in ((read(f),v) for v in expected))
    new = bytes(range(256))
    ok = exchange([['SET','key-a','old'],['SET','key-b','other']], [Simple(b'OK')]*2)
    ok &= exchange([['GET','key-a'],['SET','key-a',new]], [b'old',Simple(b'OK')])
    ok &= exchange([['GET','key-b'],['GET','key-a'],['GET','absent']], [b'other',new,None])
    return dict(overwrite=ok,
                increment=exchange([['INCR','n'],['GET','n']], [2,b'2']),
                ordered_mget=exchange([['MGET','key-b','absent','key-a']], [[b'other',None,new]]))


def binding(engine, cores):
    return hashlib.sha256(canonical([engine['sha256'],engine['launch_sha256'],cores,*tuning.identity(engine,cores)])).hexdigest()


def supported(scope, records):
    required = {cmd[0] for cmd,_ in PROBES[:4]} | {'overwrite'}
    if scope == 'full':
        required.update(cmd[0] for cmd,_ in PROBES)
        required.update(('SET EX','increment','ordered_mget'))
    for name, result in records.items():
        missing = sorted(k for k in required if result.get(k) is not True)
        require(not missing, f'{name}: unsupported behavior {missing}; no partial comparison')


def candidates(client_count):
    base = max(t for t in (1,2,4,8,16,32,64) if t <= client_count)
    return [(min(base,32),32), (base,64), (base,128)]


def choose(data, client_count, windows, available):
    trials = data['trials']
    options = candidates(client_count)
    # Evaluate the worst loss across services AND workloads.
    if 'families' in data:
        trials = {(name,k):rows for name,family in data['families'].items() for k,rows in family.items()}
    # Equal weight per service. Minimize the worst relative loss, prefer less concurrency on ties.
    def quality(i):
        return min(rows[i]['rate']/max(r['rate'] for r in rows) for rows in trials.values())
    require(all(len(rows)==len(options) and all(r['rate']>0 and r['extra']>=0 for r in rows)
                for rows in trials.values()), 'invalid pilot metrics')
    safe = [i for i in range(len(options)) if all(
        evidence.client_within_limit(rows[i]['busy']) for rows in trials.values())]
    idx = max(safe or range(len(options)),key=quality)
    threads, clients = options[idx]
    overhead = max(r['extra'] for rows in trials.values() for r in rows)
    scaling = max((r['scale'] for rows in data.get('scaling',{}).values() for r in rows.values()),default=1)
    if data.get('scaling'):
        overhead = max(overhead,max(r['extra'] for rows in data['scaling'].values() for r in rows.values()))
    per_window = available/windows - 1.1 - overhead*1.15
    duration = min(5,math.floor(per_window))
    require(duration >= 2, f'pilot projects over budget ({overhead:.3f}s overhead); no windows scored')
    return dict(threads=threads,clients=clients,seconds=duration,
                headroom=bool(safe) and scaling <= 1.10,overhead=overhead,scale=scaling,index=idx)


def validate_contracts(plan):
    data = plan['pilot']
    names = set(plan['engines'])
    from two_hour import tiers
    limits = tiers(len(plan['server_cpus']))
    require(set(data['contracts']) == set(data['families']) == names, 'pilot service coverage')
    for name,engine in plan['engines'].items():
        tuning.validate(engine,limits)
        contracts = data['contracts'][name]
        require(set(contracts)==set(map(str,limits)), 'missing CPU contract')
        for n in limits:
            row = contracts[str(n)]
            require(row['binding']==binding(engine,n), 'correctness binding changed')
            supported(plan['scope'],{name:row['caps']})
        family = data['families'][name]
        require(set(family)=={'-get-64B-','-mix-','-get-4096B-'} and
                all(len(rows)==3 for rows in family.values()), 'calibration coverage')
        require(family['-get-64B-']==data['trials'][name], 'pilot mismatch')
        require(data['capabilities'][name]=={k:all(c['caps'].get(k) is True for c in contracts.values())
                for k in contracts[str(limits[-1])]['caps']}, 'capability mismatch')
        if plan['selection']['threads']>1:
            checks = data['scaling'][name]
            require(set(checks)==set(family), 'missing thread comparison')
            for k,r in checks.items():
                require(r['rate']>0 and r['extra']>=0 and r['scale']==family[k][plan['selection']['index']]['rate']/r['rate'],
                        'invalid scale evidence')


def collect(plan, folder, start):
    folder.mkdir()
    from two_hour import tiers
    tuning.calibrate(plan,plan['engines'],folder/'thread-calibration',window)
    data = dict(capabilities={}, trials={}, families={}, scaling={}, contracts={})
    limits = tiers(len(plan['server_cpus']))
    for name,engine in plan['engines'].items():
        out = folder/name
        out.mkdir()
        contracts = data['contracts'][name] = {}
        for n in limits:
            dest = out/('cpu'+str(n))
            dest.mkdir()
            caps = window(dict(plan,server_cpus=plan['server_cpus'][:n]),engine,None,dest)
            contracts[str(n)] = dict(binding=binding(engine,n),caps=caps)
        data['capabilities'][name] = {k:all(c['caps'].get(k) is True for c in contracts.values())
                                     for k in caps}
    (folder/'capabilities.json').write_bytes(canonical(data['capabilities']))
    supported(plan.get('requested_scope',plan['scope']),data['capabilities'])
    cases = {k:next(c for c in plan['cases'] if c['cores']==limits[-1] and k in c['name'])
             for k in ('-get-64B-', '-mix-', '-get-4096B-')}

    def trial(name, key, label, threads, clients):
        case = json.loads(canonical(cases[key]))
        case['args'][1],case['args'][3] = str(threads),str(clients//threads)
        if label=='half':
            case['args'] = evidence.reduced(case['args'])
        case['threads'] = int(case['args'][1])
        dest = folder/name/(key+str(label))
        dest.mkdir()
        t = time.monotonic()
        receipt = window(plan,plan['engines'][name],case,dest)
        extra = max(0,time.monotonic()-t-3.1)
        (dest/'receipt.json').write_bytes(canonical(receipt))
        raw = json.loads((dest/'measure.json').read_bytes())['ALL STATS']
        busy = evidence.busiest(receipt['thread_samples'],receipt['hz'])
        return dict(rate=raw['Totals']['Ops/sec'],extra=extra,
                    busy=max(busy,raw['CPU']['avg_cpu_utilization_pct']) if busy is not None else None)

    count = len(plan['client_cpus'])
    for name in plan['engines']:
        family = data['families'][name] = {}
        for key in cases:
            family[key] = [trial(name,key,i,*option) for i,option in enumerate(candidates(count))]
        data['trials'][name] = family['-get-64B-']
    selected = choose(data,count,1,7200)
    if selected['threads'] > 1:
        for name,family in data['families'].items():
            data['scaling'][name] = {}
            for key,rows in family.items():
                half = trial(name,key,'half',selected['threads'],selected['clients'])
                half['scale'] = rows[selected['index']]['rate']/half['rate']
                data['scaling'][name][key] = half
    data['elapsed'] = math.ceil(time.monotonic()-start)
    (folder/'pilot.json').write_bytes(canonical(data))
    return data
