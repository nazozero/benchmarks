"""Evidence collected outside the measured server workload."""
from pathlib import Path
import socket
import time

from correctness.wire import pack, read

EXPECTED = dict(appendonly='no', save='', maxmemory='0', **{'maxmemory-policy':'noeviction'})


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
    start, first = samples[0]
    end, last = samples[-1]
    if end-start < 1_000_000_000:
        return None
    return max((100e9*(last[k]-first[k])/hz/(end-start) for k in first.keys() & last.keys()),
               default=None)


def reduced(args):
    args = args.copy()
    t, c = args.index('-t')+1, args.index('-c')+1
    if int(args[t]) > 1:
        args[t], args[c] = str(int(args[t])//2), str(int(args[c])*2)
    return args
