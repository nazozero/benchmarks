"""Disposable capability and capacity probes. No pilot score enters a comparison."""
import json
import math
import socket
import time

from correctness.wire import pack, read
from measure import require, window
from suite import canonical
import evidence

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
            if expected is None:
                ok = type(value) is int and 0 < value <= 120000
            elif type(expected) is int:
                ok = type(value) is int and ok
            result['SET EX' if len(cmd)==5 else cmd[0]] = ok
        return result


def supported(scope, records):
    required = {cmd[0] for cmd,_ in PROBES[:4]}
    if scope == 'full':
        required.update(cmd[0] for cmd,_ in PROBES)
        required.add('SET EX')
    for name, result in records.items():
        missing = sorted(k for k in required if not result.get(k))
        require(not missing, f'{name}: unsupported behavior {missing}; no partial comparison')


def candidates(client_count):
    base = max(t for t in (1,2,4,8,16,32,64) if t <= client_count)
    return [(max(1,base//2),32), (base,64), (base,128)]


def choose(data, client_count, windows, available):
    trials = data['trials']
    options = candidates(client_count)
    # Equal weight per service. Minimize the worst relative loss, prefer less concurrency on ties.
    def quality(i):
        return min(rows[i]['rate']/max(r['rate'] for r in rows) for rows in trials.values())
    safe = [i for i in range(len(options)) if all(
        rows[i]['busy'] is not None and rows[i]['busy'] < 85 for rows in trials.values())]
    idx = max(safe or range(len(options)),key=quality)
    threads, clients = options[idx]
    overhead = max(r['extra'] for rows in trials.values() for r in rows)
    per_window = available/windows - 1.1 - overhead*1.15
    duration = min(5,math.floor(per_window))
    require(duration >= 2, f'pilot projects over budget ({overhead:.3f}s overhead); no windows scored')
    return dict(threads=threads,clients=clients,seconds=duration,
                headroom=bool(safe),overhead=overhead)


def collect(plan, folder, start):
    folder.mkdir()
    data = dict(capabilities={},trials={})
    for name,engine in plan['engines'].items():
        out = folder/name
        out.mkdir()
        data['capabilities'][name] = window(plan,engine,None,out)
    (folder/'capabilities.json').write_bytes(canonical(data['capabilities']))
    supported(plan.get('requested_scope',plan['scope']),data['capabilities'])
    for name,engine in plan['engines'].items():
        rows = data['trials'][name] = []
        for i,(threads,clients) in enumerate(candidates(len(plan['client_cpus']))):
            case = json.loads(canonical(plan['cases'][0]))
            case['args'][1],case['args'][3] = str(threads),str(clients//threads)
            case['threads'] = threads
            dest = folder/name/str(i)
            dest.mkdir()
            t = time.monotonic()
            receipt = window(plan,engine,case,dest)
            extra = max(0,time.monotonic()-t-3.1)
            (dest/'receipt.json').write_bytes(canonical(receipt))
            raw = json.loads((dest/'measure.json').read_bytes())['ALL STATS']
            busy = evidence.busiest(receipt['thread_samples'],receipt['hz'])
            rows.append(dict(rate=raw['Totals']['Ops/sec'],extra=extra,
                             busy=max(busy,raw['CPU']['avg_cpu_utilization_pct']) if busy is not None else None))
    data['elapsed'] = math.ceil(time.monotonic()-start)
    (folder/'pilot.json').write_bytes(canonical(data))
    return data
