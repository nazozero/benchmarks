"""Evidence collected outside the measured server workload."""
from pathlib import Path
import socket
import time

from correctness.wire import pack, read

CLIENT_BUSY_LIMIT = 95


def client_within_limit(percent):
    return percent is not None and 0 <= percent <= CLIENT_BUSY_LIMIT


EXPECTED = dict(appendonly='no', save='', maxmemory='0', **{'maxmemory-policy':'noeviction'})


def thread_count(port,key):
    # Some servers accept the startup option but omit it from CONFIG GET.
    with socket.create_connection(('127.0.0.1',port),timeout=2) as sock, sock.makefile('rb') as f:
        sock.sendall(pack(['CONFIG','GET',key]))
        reply=read(f)
    if isinstance(reply,list) and len(reply)==2 and reply[0]==key.encode():
        return int(reply[1])
    return None


def settings(port):
    # Only query allowlisted keys. Never record an unrestricted CONFIG dump.
    result = dict.fromkeys(EXPECTED)
    try:
        with socket.create_connection(('127.0.0.1', port), timeout=.5) as sock, sock.makefile('rb') as f:
            sock.sendall(b''.join(pack(['CONFIG', 'GET', k]) for k in EXPECTED))
            for key in EXPECTED:
                reply = read(f)
                if (isinstance(reply, list) and len(reply) == 2 and reply[0] == key.encode()
                        and isinstance(reply[1], bytes)):
                    result[key] = reply[1].decode('ascii').strip().lower()
    except (OSError, EOFError, ValueError):
        pass
    return result


def config_status(before, after):
    for values in (before, after):
        if any(values.get(k) is not None and values[k] != v for k,v in EXPECTED.items()):
            return 'mismatch'
    return 'matched' if before == after == EXPECTED else 'unknown'


def runtime(port, pid):
    # A separate allowlist avoids exporting INFO fields such as paths and IDs.
    result = {}
    try:
        with socket.create_connection(('127.0.0.1',port),timeout=.5) as sock, sock.makefile('rb') as f:
            sock.sendall(pack(['INFO']))
            raw = read(f)
            if isinstance(raw, bytes):
                for line in raw.decode('ascii',errors='ignore').splitlines():
                    k, _, v = line.partition(':')
                    if k in ('aof_enabled','rdb_bgsave_in_progress','rdb_saves','evicted_keys',
                             'maxmemory','maxmemory_policy','io_threads_active'):
                        result[k] = v.strip().lower()
    except (OSError, EOFError, ValueError):
        pass
    process = Path('/proc')/str(pid)
    result['threads'] = len(list((process/'task').iterdir()))
    try:
        result['write_bytes'] = int(dict(row.split(': ') for row in
            (process/'io').read_text().splitlines())['write_bytes'])
    except (OSError, KeyError, ValueError):
        pass
    return result


def equivalence(before, after, start, end):
    config = config_status(before, after)
    for state in (start, end):
        for k, v in [('aof_enabled','0'), ('rdb_bgsave_in_progress','0'),
                     ('maxmemory','0'), ('maxmemory_policy','noeviction')]:
            if k in state and state[k] != v:
                return 'mismatch'
    for key in ('rdb_saves','evicted_keys'):
        if start.get(key) != end.get(key):
            return 'mismatch'
    if config == 'mismatch':
        return config
    # INFO can supply three missing fields. It cannot prove the snapshot
    # schedule is disabled. A silent disk alone is not proof of equivalence.
    for config_row, runtime_row in ((before,start),(after,end)):
        for k, alias in [('appendonly','aof_enabled'),('maxmemory','maxmemory'),
                         ('maxmemory-policy','maxmemory_policy'),('save',None)]:
            if config_row.get(k) is None and alias not in runtime_row:
                return 'unknown'
    return 'matched'


def snapshot(pid):
    ticks = {}
    try:
        for task in Path(f'/proc/{pid}/task').iterdir():
            try:
                fields = (task/'stat').read_text().rsplit(')', 1)[1].split()
                ticks[task.name] = int(fields[11]) + int(fields[12])
            except (FileNotFoundError, ProcessLookupError):
                continue
    except (FileNotFoundError, ProcessLookupError):
        pass
    return [time.monotonic_ns(), ticks]


def busiest(samples, hz):
    if hz <= 0 or len(samples) < 2:
        return None
    if samples[-1][0]-samples[0][0] < 1_000_000_000:
        return None
    # Use sliding one-second spans to avoid hiding saturation under an idle
    # tail. Also include the observed lifetime of workers that exit sooner.
    lifetimes = {}
    previous = -1
    for stamp, ticks in samples:
        if stamp <= previous or not ticks:
            return None
        previous = stamp
        for tid, tick in ticks.items():
            series = lifetimes.setdefault(tid, [])
            if series and tick < series[-1][1]:
                return None
            series.append((stamp,tick))
    peak = 0
    for series in lifetimes.values():
        if len(series)<2:
            return None
        left = 0
        for end,last in series[1:]:
            while end-series[left+1][0] >= 1_000_000_000:
                left += 1
            start,first = series[left]
            if end-start >= 1_000_000_000 or end==series[-1][0]:
                peak = max(peak,100e9*(last-first)/hz/(end-start))
    return peak


def reduced(args):
    args = args.copy()
    t, c = args.index('-t')+1, args.index('-c')+1
    if int(args[t]) > 1:
        args[t], args[c] = str(int(args[t])//2), str(int(args[c])*2)
    return args
