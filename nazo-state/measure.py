"""Linux, foreground servers only. Never connect to a pre-existing database."""
import json
import evidence
import os
from pathlib import Path
import math
import re
import signal
import socket
import subprocess
import tempfile
import time

from correctness.features import verify_loaded
from correctness.wire import pack, read
from suite import digest


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def cpu_groups():
    yield from controller_groups("cpu")


def controller_groups(controller):
    groups = [line.split(':', 2) for line in Path('/proc/self/cgroup').read_text().splitlines()]
    v1 = next((path for _, controllers, path in groups if controller in controllers.split(',')), None)
    rel = v1 or next(path for num, _, path in groups if num == '0')
    for line in Path('/proc/self/mountinfo').read_text().splitlines():
        prefix, suffix = line.split(' - ', 1)
        kind, _, opts = suffix.split()[:3]
        if (kind == 'cgroup' and v1 and controller in opts.split(',')) or (kind == 'cgroup2' and not v1):
            base, mount = prefix.split()[3:5]
            root = Path(mount)
            if Path(rel).is_relative_to(base):
                group = (root / Path(rel).relative_to(base)).resolve()
                if group.is_relative_to(root) and (controller != 'cpu' or (group/'cpu.stat').is_file()):
                    break
    else:
        raise ValueError('cannot locate '+controller+' cgroup')
    while True:
        yield group
        if group == root:
            break
        group = group.parent


def resp(f):
    line = f.readline()
    require(line.endswith(b'\r\n'), 'truncated RESP')
    tag, value = line[:1], line[1:-2]
    if tag == b'+':
        return value
    if tag == b':':
        return int(value)
    if tag == b'$' and int(value) >= 0:
        data = f.read(int(value)+2)
        require(data.endswith(b'\r\n'), 'short bulk')
        return data[:-2]
    if tag == b'*' and int(value) >= 0:
        return [resp(f) for _ in range(int(value))]
    raise ValueError(f'unexpected server reply {line[:160]!r}')


START = 10**12  # fixed-width integer RESP replies throughout the campaign


def query(port, rows):
    total = 0

    def check(actual, expected):
        nonlocal total
        if isinstance(expected, tuple):
            require(actual in expected, 'corrupt or misplaced write')
            total += int(actual == expected[1])
        elif expected is None:
            require(isinstance(actual, bytes) and actual.isdigit() and len(actual) == 13
                    and int(actual) >= START, 'invalid counter')
            total += int(actual) - START
        else:
            require(actual == expected, 'verification failed')

    with socket.create_connection(('127.0.0.1', port), timeout=30) as sock, sock.makefile('rb') as f:
        buf = bytearray()
        pending = []
        for args, expected in rows:
            buf.extend(b'*%d\r\n' % len(args))
            for arg in args:
                arg = str(arg).encode() if not isinstance(arg, bytes) else arg
                buf.extend(b'$%d\r\n' % len(arg)+arg+b'\r\n')
            pending.append(expected)
            if len(pending) >= 256 or len(buf) >= 1048576:
                sock.sendall(buf)
                for exp in pending:
                    check(resp(f), exp)
                buf.clear()
                pending.clear()
        if pending:
            sock.sendall(buf)
            for exp in pending:
                check(resp(f), exp)
    return total


def writes(case):
    return case['family'] == 'kv' and 'cores' in case and not case.get('ttl') and (
        not case['args'][case['args'].index('--ratio')+1].startswith('0:'))


def records(case, preload, *, initial=False):
    x = (b'z' if case['family'] == 'nx' else b'x') * case['size']
    for i in range(1, case['keys']+1):
        key = f'memtier-{i}'
        if writes(case):
            # Per-key sentinel. Unvisited keys may legitimately retain it under skew.
            init = str(i).encode().ljust(case['size'], b'z')
            if preload:
                yield ['SET', key, init], b'OK'
            else:
                yield ['GET', key], init if initial else (init, x)
            continue
        match case['family']:
            case 'counter':
                yield (['SET', key, START], b'OK') if preload else (['GET', key], None)
            case 'field':
                if 'fields' in case:
                    if not preload:
                        yield ['HLEN', key], case['fields']
                    for j in range(1, case['fields']):
                        field = f'pad{j}'
                        if preload:
                            yield ['HSET', key, field, j], 1
                        else:
                            yield ['HGET', key, field], str(j).encode()
                yield (['HSET', key, 'f', START], 1) if preload else (['HGET', key, 'f'], None)
            case 'kv' | 'batch' | 'nx':
                yield (['SET', key, x], b'OK') if preload else (['GET', key], x)
            case 'hash':
                yield (['HSET', key, 'f', x], 1) if preload else (['HGET', key, 'f'], x)
            case 'set':
                yield (['SADD', key, 'f'], 1) if preload else (['SISMEMBER', key, 'f'], 1)
            case 'list':
                yield (['RPUSH', key, x], 1) if preload else (['LRANGE', key, 0, -1], [x])
            case 'zset':
                yield (['ZADD', key, 1, 'f'], 1) if preload else (['ZSCORE', key, 'f'], b'1')
            case 'stream':
                yield ((['XADD', key, '1-0', 'f', x], b'1-0') if preload else
                       (['XRANGE', key, '-', '+'], [[b'1-0', [b'f', x]]]))
            case _:
                raise ValueError('unknown family')


def setup_rows(case):
    # Keep all writes before all reads. Verify the key count and every value.
    yield from records(case,True)
    yield ['DBSIZE'],case['keys']
    yield from records(case,False,initial=True)


def verify(port, case, count=0, *, initial=False, batch=None):
    query(port, [(['DBSIZE'], case['keys'])])
    rows=records(case, False, initial=initial)
    total=batch('initial' if initial or not writes(case) else 'final',rows) if batch else query(port,rows)
    if writes(case) and not initial:
        require(0 < total <= count, 'no confirmed writes or impossible write count')
        return total
    if case['family'] in ('counter', 'field'):
        require(total == count, 'acknowledged count does not match stored increments')


def verify_expiry(port, case, first_write):
    # Pipeline bounded batches. A key may expire between GET and PTTL.
    low, high = case['ttl']
    start = time.monotonic()
    live = 0
    minimum, maximum = high*1000, 0
    with socket.create_connection(('127.0.0.1', port), timeout=30) as sock, sock.makefile('rb') as f:
        for base in range(1, case['keys']+1, 256):
            keys = [f'memtier-{i}' for i in range(base, min(base+256, case['keys']+1))]
            sock.sendall(b''.join(pack([op, k]) for k in keys for op in ('GET', 'PTTL')))
            for _ in keys:
                value, ttl = read(f), read(f)
                if value is not None:
                    require(value == b'x'*case['size'], 'bad TTL value')
                if case['expiring'] and ttl == -2:
                    continue
                require(value is not None and 0 <= ttl <= high*1000, 'missing or invalid expiry')
                live += 1
                minimum, maximum = min(minimum, ttl), max(maximum, ttl)
    require(live > 0 and minimum < maximum, 'no observable TTL variation')
    if case['expiring']:
        time.sleep(max(0, high+.1-(time.monotonic()-start)))
        query(port, [(['EXISTS', f'memtier-{i}'], 0) for i in range(1, case['keys']+1)])
        query(port, [(['DBSIZE'], 0)])
    else:
        require(minimum >= (low-(time.monotonic()-first_write)-.1)*1000,
                'premature expiry')
        query(port, [(['DBSIZE'], case['keys'])])
    return dict(live=live, min_pttl_ms=minimum, max_pttl_ms=maximum)


def metrics(raw, case=None):
    t = raw['ALL STATS']['Totals']
    runtime = raw['ALL STATS']['Runtime']
    require(runtime['Interrupted'] == 'false' and runtime['Unanswered requests'] == 0, 'not drained')
    require(not any(t.get(k) for k in ('Errors', 'Retry Attempts', 'Retried Ops')), 'retry')
    for key in ('Connection Errors', 'Misses/sec'):
        if key == 'Misses/sec' and case and case.get('expiring'):
            continue
        require(t[key] == 0, f'{key}: {t[key]}')
    pct = {float(k[1:]): v for k, v in t['Percentile Latencies'].items() if k.startswith('p')}
    count, rate = t['Count'], t['Ops/sec']
    require(count > 0 and rate > 0, 'empty run')
    require(sum(row['Count'] for row in t['Time-Serie'].values()) == count, 'inconsistent count')
    require(0 < pct[50] <= pct[99] <= pct[99.9], 'invalid latency')
    require(all(math.isfinite(x) for x in (rate, pct[50], pct[99], pct[99.9])), 'nonfinite metrics')
    return dict(count=count, ops_s=rate, elapsed=count/rate, p50_us=pct[50]*1000,
                p99_us=pct[99]*1000, p999_us=pct[99.9]*1000)


def response_bytes(raw, case):
    t = raw['ALL STATS']
    if 'pattern' in case:
        config = raw['configuration']
        require(config['key_pattern'] == case['pattern'] and config['ratio'] == case['ratio'],
                'unexpected memtier pattern or ratio')
        if 'ttl' in case:
            require(config['expiry_range'] == '%d:%d' % tuple(case['ttl']), 'unexpected TTL range')
    bulk = case['size'] + len(str(case['size'])) + 5
    count = t['Totals']['Count']
    if case['family'] == 'kv':
        gets = hits = t['Gets']['Count']
        if case.get('expiring'):
            elapsed = count / t['Totals']['Ops/sec']
            misses = round(t['Totals']['Misses/sec'] * elapsed)
            require(0 <= misses <= gets, 'invalid misses')
            require(abs(t['Totals']['Misses/sec'] * elapsed - misses) < .2, 'miss count mismatch')
            hits -= misses
            require(abs(t['Gets']['Hits/sec'] * elapsed - hits) < .5, 'hit count mismatch')
        sets = t['Sets']['Count']
        require(all(type(v) is int and v >= 0 for v in (gets,sets,count))
                and gets+sets == count, 'unclassified operation')
        if 'cores' in case:
            ratio = case['args'][case['args'].index('--ratio')+1]
            a, b = map(int,ratio.split(':'))
            clients = int(case['args'][1])*int(case['args'][3])
            # Each connection can stop part-way through one SET:GET cycle.
            require(abs(sets*(a+b)-count*a) <= clients*a*b
                    and (not a or sets) and (not b or gets), 'actual SET:GET ratio differs from plan')
            config = raw.get('configuration',{})
            require(config.get('ratio') == ratio and
                    config.get('key_pattern') == case['args'][case['args'].index('--key-pattern')+1],
                    'wrong client workload')
        expected = hits*bulk + (count-hits)*5
    elif case['family'] == 'nx':
        expected = 5 * count  # RESP2 nil bulk reply on existing keys
    elif case['family'] == 'batch':
        width = case['width']
        expected = (len(str(width)) + 3 + width * bulk) * count
    elif case['family'] in ('counter', 'field'):
        expected = 16*count
    else:
        expected = count*{'HGET': bulk, 'HSET': 4, 'SISMEMBER': 4, 'ZSCORE': 7,
                          'LINDEX': bulk, 'XRANGE': bulk+28}[case['args'][case['args'].index('--command')+1].split()[0]]
    observed = sum(r['Bytes RX'] for r in t['Totals']['Time-Serie'].values())
    require(observed == expected, 'wrong aggregate RESP2 response size')


def memory(pid):
    stats = {}
    for line in Path(f'/proc/{pid}/smaps_rollup').read_text().splitlines():
        name, _, value = line.partition(':')
        if name in ('Pss', 'Pss_Anon', 'Pss_File', 'Rss', 'Swap'):
            stats[name] = int(value.split()[0])
    require(stats.pop('Swap') == 0 and len(stats) == 4, 'swap or missing smaps')
    return stats


def cpu(pid):
    # Linux MAKE_PROCESS_CPUCLOCK(pid, CPUCLOCK_SCHED), including exited threads.
    return time.clock_gettime_ns((~pid << 3) | 2)


def launch(argv, cores, folder, log):
    return subprocess.Popen(argv, cwd=folder, stdout=log, stderr=subprocess.STDOUT,
                            start_new_session=True, preexec_fn=lambda: os.sched_setaffinity(0, cores),
                            env={**({'DOTNET_ROOT': os.environ['DOTNET_ROOT']} if 'DOTNET_ROOT' in os.environ else {}), 'PATH': '/usr/local/bin:/usr/bin:/bin', 'LC_ALL': 'C',
                                 'HOME': str(folder), 'TMPDIR': str(folder)})


def wait_exit(proc,timeout):
    # Python's timed wait polls with sleeps up to 50 ms on older Linux runtimes.
    if hasattr(os,'pidfd_open') and isinstance(proc,subprocess.Popen):
        import select
        try:
            fd=os.pidfd_open(proc.pid)
        except OSError:
            pass
        else:
            try:
                poll=select.poll()
                poll.register(fd,select.POLLIN)
                if not poll.poll(math.ceil(timeout*1000)):
                    raise subprocess.TimeoutExpired(proc.args,timeout)
                return proc.wait()
            finally:
                os.close(fd)
    return proc.wait(timeout=timeout)


def stop(proc):
    try:
        os.killpg(proc.pid, signal.SIGTERM)
        wait_exit(proc,5)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()
    except ProcessLookupError:
        proc.wait()


def check_owner(server, port, cpus):
    base=Path('/proc') / str(server.pid)
    owned=set()
    for fd in (base/'fd').iterdir():
        try:
            owned.add(os.readlink(fd))
        except FileNotFoundError:
            continue
    # LISTEN entries precede the potentially large TIME_WAIT tail.
    with Path('/proc/net/tcp').open() as table:
        next(table)
        for line in table:
            fields=line.split()
            if (fields[1]==f'0100007F:{port:04X}' and fields[3]=='0A'
                    and 'socket:['+fields[9]+']' in owned):
                break
        else:
            raise ValueError('foreground loopback listener required')
    check_affinity(server.pid, cpus)


def check_affinity(pid, cpus):
    base = Path('/proc') / str(pid)
    for task in (base/'task').iterdir():
        try:
            require(os.sched_getaffinity(int(task.name)) <= set(cpus), 'process escaped CPU budget')
            require(not (task/'children').read_text().strip(), 'child outside accounting')
        except (FileNotFoundError, ProcessLookupError):
            continue


def check_features(port, pid, engine):
    verify_loaded(pid, engine.get('module_hashes', {}))
    required = engine.get('required_commands')
    if required:
        with socket.create_connection(('127.0.0.1', port), timeout=5) as sock, sock.makefile('rb') as f:
            sock.sendall(pack(['COMMAND']))
            available = {row[0].decode().upper() for row in read(f) if row}
        missing = set(required) - available
        require(not missing, f'missing feature commands: {sorted(missing)}')


def window(plan, engine, case, out):
    with tempfile.TemporaryDirectory(dir=plan['disk']) as temp, (out/'server.log').open('wb') as log:
        folder = Path(temp)
        with socket.socket() as test:
            test.bind(('127.0.0.1', 0))
            port = test.getsockname()[1]
        import tuning
        cores=len(plan['server_cpus'])
        argv = [s.replace('{cores}', str(cores)).replace('{port}', str(port)).replace('{dir}', temp)
                for s in tuning.arguments(engine,cores)]
        if engine.get('persistence'):
            import fleet
            fleet.configure(folder,engine)
        server = launch(argv, plan['server_cpus'], folder, log)
        try:
            deadline=time.monotonic()+30
            while True:
                require(server.poll() is None, 'server exited during startup')
                try:
                    with socket.create_connection(('127.0.0.1', port), timeout=1):
                        break
                except OSError:
                    require(time.monotonic()<deadline, "server startup timeout")
                    time.sleep(.005)
            check_owner(server, port, plan['server_cpus'])
            check_features(port, server.pid, engine)
            require(digest(Path(f'/proc/{server.pid}/exe')) == engine['sha256'], 'wrong executable')
            query(port, [(['PING'], b'PONG'), (['DBSIZE'], 0)])

            if engine.get('persistence'):
                policy=fleet.confirm(port,engine)
                if plan.get('recover_only'):
                    return dict(fleet.recover(server,port,argv,plan['server_cpus'],folder,log),confirmation=policy)
            selected=tuning.setting(engine,cores)
            reported=None
            if selected is not None and tuning.kind(engine) in tuning.FLAGS:
                key=tuning.FLAGS[tuning.kind(engine)][2:]
                reported=evidence.thread_count(port,key)
                require(reported is None or reported==selected,'server thread setting mismatch')
            if case is None:
                from pilot import capabilities, semantics
                caps = capabilities(port)
                caps.update(semantics(port))
                return caps
            dataset = case.get('family') == 'dataset'
            custom = dataset or case.get('family') == 'extended'
            if custom:
                import extended
                if 'probe_cases' in plan:
                    return {c['name']:missing for i,c in enumerate(plan['probe_cases'])
                            if (missing:=extended.probe(port,c['op'],i))}
                program = out/'cycle.txt'
            timed = plan.get('profile') == 'two-hour'
            before = evidence.settings(port) if timed else None

            def run(phase, args, duration):
                dest = out/(phase+'.json')
                path = out/(phase+'.log')
                cmd = [plan['client'], '-s', '127.0.0.1', '-p', str(port),
                       '--print-percentiles=50,99,99.9', '--json-out-file='+str(dest), *args]
                if custom:
                    cmd = [plan['cycle_client'],str(port),str(duration),str(case['threads']),str(program)]
                    if dataset:
                        cmd = [plan['dataset_client'],str(port),str(duration),str(case['threads']),
                               str(case['keys']),case['op'],str(case['seed']),phase]
                    path = dest
                (out/(phase+'.argv')).write_text(json.dumps(cmd))
                samples, threads = [], []
                stats = [g/'cpu.stat' for g in cpu_groups() if (g/'cpu.stat').is_file()]
                def throttled():
                    return sum(int(dict(line.split() for line in stat.read_text().splitlines()).get('nr_throttled', 0))
                               for stat in stats)
                initial = throttled()
                with path.open('wb') as trace:
                    t0, start = time.monotonic(), cpu(server.pid)
                    proc = launch(cmd, plan['client_cpus'], folder, trace)
                    try:
                        while proc.poll() is None:
                            elapsed = time.monotonic()-t0
                            require(elapsed < duration+60, 'generator timed out')
                            if engine.get('persistence') and duration>=fleet.STABILITY_SECONDS:
                                require(os.statvfs(folder).f_bavail*os.statvfs(folder).f_frsize>8*2**30,
                                        'low disk space during persistence test')
                            if phase == 'measure':
                                samples.append([elapsed, memory(server.pid)])
                                if timed and .1 <= elapsed <= duration-.15:
                                    check_affinity(proc.pid, plan['client_cpus'])
                                    check_affinity(server.pid, plan['server_cpus'])
                                    threads.append(evidence.snapshot(proc.pid))
                            try:
                                # Keep the original PSS cadence but reduce end-of-window polling lag.
                                remaining = duration - elapsed
                                wait_exit(proc,.025 if duration >= 2 and remaining < .21 else .2)
                            except subprocess.TimeoutExpired:
                                pass
                        used, wall = cpu(server.pid)-start, time.monotonic()-t0
                        require(proc.returncode == 0, 'generator failed')
                    finally:
                        if proc.poll() is None:
                            stop(proc)
                require(not re.search(r'error response|failed to|no reply|MISCONF|timeout:|connection refused',
                                      path.read_text(errors='replace'), re.I), 'client error')
                raw = json.loads(dest.read_bytes())
                if custom:
                    result = extended.stats(raw,case,duration)
                else:
                    result = metrics(raw, case)
                    response_bytes(raw, case)
                if phase != 'preload':
                    require(duration*.98 <= result['elapsed'] <= duration*1.1+.05, 'wrong test duration')
                require(plan.get('profile') == 'smoke' or initial == throttled(), 'CPU throttled')
                result_row = dict(server_threads_selected=selected,server_threads_reported=reported,cpu_ns=used, wall=wall, samples=samples, completed=result['count'])
                if engine.get('persistence') and phase=='measure':
                    require(fleet.confirm(port,engine)==policy,'persistence policy changed')
                    result_row.update(persistence=engine['persistence'],confirmation=policy)
                if timed:
                    result_row.update(thread_samples=threads, hz=os.sysconf('SC_CLK_TCK'))
                return result_row

            def batch(phase,rows):
                if 'prep_client' not in plan or dataset:
                    return query(port,rows)
                import prepare
                return prepare.run(plan,port,case,folder,out,phase,rows)

            if custom:
                if dataset:
                    import datasets
                    import hardware
                    available = hardware.snapshot()['memory']['MemAvailable']
                    require(min([available,*datasets.headroom()]) >= 2*case['keys']*case['value_bytes'],
                            'insufficient memory for frozen dataset')
                    preload=datasets.transfer(plan,case,port,folder,out,'preload')
                    checks = [(['DBSIZE'],case['keys'])]
                else:
                    checks=extended.prepare_cached(plan.get('prep_cache',{}),case,program,batch)
                batch('checks',checks)
                run('warmup',[],plan['warmup'])
                batch('checks',checks)
                time.sleep(plan['settle'])
                check_owner(server,port,plan['server_cpus'])
                baseline = evidence.runtime(port,server.pid)
                receipt = run('measure',[],case['seconds'])
                check_owner(server,port,plan['server_cpus'])
                if dataset:
                    query(port,checks)
                    verified=datasets.transfer(plan,case,port,folder,out,'verify')
                    datasets.verify_changes(case,receipt['completed'],verified['changed'])
                    receipt.update(changed_keys=verified['changed'],bulk=dict(preload=preload,verify=verified))
                else:
                    batch('checks',checks)
                return dict(receipt,server=argv,verified=case['keys'],
                            config_before=before,config_after=evidence.settings(port),
                            runtime_before=baseline,runtime_after=evidence.runtime(port,server.pid))
            def reset():
                if 'prep_client' in plan and not case['preload']:
                    require(batch('reset',setup_rows(case))==0,'wrong initial counter value')
                else:
                    if case['preload']:
                        run('preload',case['preload'],900)
                    else:
                        batch('setup',records(case,True))
                    verify(port,case,initial=True,batch=batch)
            reset()
            if case.get('expiring'):
                query(port, [(['EXPIRE', f'memtier-{i}', 1], 1) for i in range(1, case['keys']+1)])
            if timed:
                baseline = evidence.runtime(port, server.pid)
            warm = case['args'].copy()
            warm[warm.index('--test-time')+1] = str(plan['warmup'])
            first_write = time.monotonic()
            warm_count = run('warmup', warm, plan['warmup'])['completed']
            if writes(case):
                # Start timed writes from a known state, even after a successful warmup.
                reset()
            time.sleep(plan['settle'])
            check_owner(server, port, plan['server_cpus'])
            receipt = run('measure', case['args'], case['seconds'])
            check_owner(server, port, plan['server_cpus'])
            if 'ttl' in case:
                receipt['expiry'] = verify_expiry(port, case, first_write)
            else:
                changed = verify(port, case, warm_count + receipt['completed'],batch=batch)
                if writes(case):
                    receipt['changed_keys'] = changed
            require(server.poll() is None, 'server died')
            if timed:
                receipt.update(config_before=before, config_after=evidence.settings(port),
                               runtime_before=baseline, runtime_after=evidence.runtime(port, server.pid))
            return dict(receipt, server=argv, verified=case['keys'])
        finally:
            if server.poll() is None:
                stop(server)
