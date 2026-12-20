"""Frozen workload definitions. No server-specific workload branches."""
import hashlib
import json
import shlex
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SPEC = '6614a4dab7292e784f54903994941f66739ef9fe'
CLIENT = '609d7a188b806ff00ac3472c7f8f486e74c72d00'


def digest(path):
    with open(path, 'rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def canonical(obj):
    return json.dumps(obj, sort_keys=True, allow_nan=False, separators=(',', ':')).encode()


def order(names, rounds, seed):
    # Williams design. Odd arm counts require the reversed square too.
    arms = sorted(names, key=lambda n: hashlib.sha256(canonical([seed, n])).digest())
    n = len(arms)
    offsets = [i // 2 if i % 2 == 0 else n - (i+1)//2 for i in range(n)]
    block = [[arms[(i+j) % n] for j in offsets] for i in range(n)]
    if n % 2:
        block += [row[::-1] for row in block]
    if rounds < 6 or rounds % len(block):
        raise ValueError(f'need >=6 rounds in multiples of {len(block)} including A/A')
    return block * (rounds // len(block))


def upstream():
    import yaml
    for file in sorted((ROOT / 'specs').glob('*.yml')):
        spec = yaml.safe_load(file.read_text())
        db, client = spec['dbconfig'], spec['clientconfig']
        assert db['check']['keyspacelen'] == 1000000
        assert db['preload_tool']['tool'] == client['tool'] == 'memtier_benchmark'
        args = shlex.split(client['arguments'])
        yield dict(name=spec['name'], origin=SPEC, sha256=digest(file),
                   preload=shlex.split(db['preload_tool']['arguments']), args=args,
                   seconds=int(args[args.index('--test-time')+1]), keys=1000000,
                   size=100, family='kv', threads=4, pipeline=10 if '--pipeline' in args else 1)


def local(name, family, clients, pipe, size, keys, seconds):
    threads = 1 if seconds == 1 else min(clients, 4)
    args = ['-t', str(threads), '-c', str(clients//threads), '--pipeline', str(pipe),
            '--distinct-client-seed', '--key-minimum=1', '--key-maximum', str(keys),
            '--data-size', str(size), '--hide-histogram', '--test-time', str(seconds)]
    if family == 'kv':
        args += ['--ratio', {'get':'0:1', 'set':'1:0', 'mix':'1:1'}[name], '--key-pattern', 'R:R']
    else:
        args += ['--command', name, '--command-key-pattern', 'R']
    return dict(name=f'{family}-{name.split()[0]}-{size}B-{keys}keys-c{clients}-p{pipe}',
                family=family, keys=keys, size=size, seconds=seconds, threads=threads,
                pipeline=pipe, args=args, preload=[])


COMPACT_WARMUP = 1
COMPACT_SETTLE = 0.1
COMPACT_SECONDS = 2
COLLECTIONS = (
    ('hash', 'HGET __key__ f'), ('hash', 'HSET __key__ f __data__'),
    ('set', 'SISMEMBER __key__ f'), ('zset', 'ZSCORE __key__ f'),
    ('list', 'LINDEX __key__ 0'), ('stream', 'XRANGE __key__ - + COUNT 1'),
)


def compact():
    def case(op, family='kv', clients=4, pipe=16, size=64, keys=8192):
        return local(op, family, clients, pipe, size, keys, COMPACT_SECONDS)

    for clients, pipe in ((1, 1), (4, 1), (4, 16), (4, 64)):
        for op in ('get', 'set', 'mix'):
            yield case(op, clients=clients, pipe=pipe)
    for size in (4096, 16384, 524288):
        for op in ('get', 'set'):
            yield case(op, size=size, keys=min(8192, (64 << 20) // size))
    for op in ('get', 'set', 'mix'):
        yield case(op, keys=16)
    for family, command in COLLECTIONS:
        yield case(command, family)
    for fields in (8, 512, 4096):
        row = case('HINCRBY __key__ f 1', 'field', size=13, keys=4)
        row['fields'] = fields
        row['name'] += f'-n{fields}'
        yield row
    for clients, pipe in ((1, 1), (4, 16)):
        yield case('INCR __key__', 'counter', clients, pipe, size=13)
    for size in (64, 524288):
        yield case('SET __key__ __data__ NX', 'nx', size=size,
                   keys=min(8192, (64 << 20) // size))
    for width in (4, 16):
        # One random key and a fixed, explicitly disclosed hot suffix.
        command = 'MGET __key__ ' + ' '.join(f'memtier-{i}' for i in range(1, width))
        row = case(command, 'batch')
        row['width'] = width
        row['name'] += f'-w{width}'
        yield row


def patterns():
    # Ratios are SET:GET. Keep this extension independent of compact.
    for label, pattern, ratio, ttl in (
        ('seq-get', 'S:S', '0:1', None),
        ('seq-set', 'S:S', '1:0', None),
        ('zipf', 'Z:Z', '1:4', None),
        ('gaussian', 'G:G', '1:4', None),
        ('ttl-long', 'R:R', '1:0', [120, 180]),
        ('ttl-short', 'R:R', '1:0', [1, 3]),
        ('ttl-mix', 'R:R', '1:99', [1, 3]),
    ):
        row = local('mix', 'kv', 4, 16, 64, 65536, 10 if ttl else 5)
        row['name'] = row['name'].replace('-mix-', '-' + label + '-')
        row.update(pattern=pattern, ratio=ratio)
        args = row['args']
        args[args.index('--ratio')+1] = ratio
        args[args.index('--key-pattern')+1] = pattern
        if pattern == 'Z:Z':
            args.append('--key-zipf-exp=1.1')
        if ttl:
            row.update(ttl=ttl, expiring=ttl[1] < row['seconds'])
            args.append('--expiry-range=%d-%d' % tuple(ttl))
        yield row


def suite(profile):
    if profile == 'patterns':
        return list(patterns())
    if profile == 'compact':
        return list(compact())
    if profile == 'redis':
        return list(upstream())
    if profile == 'mutations':
        return [local(op, family, c, p, 13, 65536, 30)
                for family, op in [('counter', 'INCR __key__'), ('field', 'HINCRBY __key__ f 1')]
                for c, p in ((1, 1), (4, 16), (16, 16))]
    if profile not in ('smoke', 'core', 'collections'):
        raise ValueError(profile)
    smoke = profile == 'smoke'
    cases = []
    if profile != 'collections':
        for c, p in ([(1, 1)] if smoke else [(1, 1), (4, 16), (16, 16), (4, 64)]):
            for size in ([64] if smoke else [64, 4096, 16384, 524288]):
                if c*p*size > 64*1024**2:
                    continue
                for op in (['get', 'set'] if smoke else ['get', 'set', 'mix']):
                    cases.append(local(op, 'kv', c, p, size, 256 if smoke else
                                       min(1000000, 67108864//size), 1 if smoke else 30))
    if profile != 'core':
        for family, command in COLLECTIONS:
            cases.append(local(command, family, 4, 16, 64, 256 if smoke else 65536, 1 if smoke else 30))
    if smoke:
        cases.extend([local('INCR __key__', 'counter', 4, 16, 13, 256, 1),
                      local('HINCRBY __key__ f 1', 'field', 4, 16, 13, 256, 1)])
    return cases
