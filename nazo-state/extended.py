"""Deterministic RESP2 cycles. One disjoint fixture per connection, pipeline depth one."""
import hashlib
import json
from pathlib import Path
import re
import socket

from correctness.wire import Simple, ReplyError, pack, read
from measure import require
from suite import canonical, digest

OPS = ('SET-NX-EX GETDEL MSET HSET HMGET HGETALL HINCRBY LRANGE '
       'SADD SISMEMBER SINTER ZADD ZINCRBY ZRANGE ZREVRANK DEL EXPIRE leaderboard queue').split()
RUST = Path(__file__).with_name('cycle.rs')
VALUE = 'v'*64
OTHER = 'w'*64
OK = Simple(b'OK')


def script(op, i):
    """Return setup, a state-preserving cycle and postconditions. Helpers count toward wall time only."""
    k = f'bench-{i:03}'
    setup, cycle, checks = [], [], []
    def run(command, expected, measured=True):
        cycle.append((command, expected, measured))
    def put(command, expected):
        setup.append((command, expected))
    if op == 'SET-NX-EX':
        run(['SET',k,VALUE,'NX','EX',120], OK)
        run(['DEL',k],1,False)
        checks.append((['EXISTS',k],0))
    elif op in ('GETDEL','DEL','EXPIRE'):
        put(['SET',k,VALUE], OK)
        if op == 'EXPIRE':
            run(['EXPIRE',k,120],1)
            run(['PERSIST',k],1,False)
            checks.append((['TTL',k],-1))
        else:
            run([op,k],VALUE.encode() if op=='GETDEL' else 1)
            run(['SET',k,VALUE],OK,False)
        checks.append((['GET',k],VALUE.encode()))
    elif op == 'MSET':
        keys = [k+'-'+str(n) for n in range(8)]
        def batch(v):
            return ['MSET',*(a for key in keys for a in (key,v))]
        put(batch(VALUE),OK)
        for v in (OTHER,VALUE):
            run(batch(v),OK)
        checks.extend((['GET',key],VALUE.encode()) for key in keys)
    elif op.startswith('H'):
        fields = [f'f{n:03}' for n in range(128)]
        values = [str(100000+n) if op=='HINCRBY' else f'{n:03}'+'x'*29 for n in range(128)]
        pairs = [a for pair in zip(fields,values) for a in pair]
        put(['HSET',k,*pairs],128)
        if op=='HSET':
            for v in ('z'*32,values[0]):
                run(['HSET',k,fields[0],v],0)
        elif op=='HMGET':
            run(['HMGET',k,*fields[:8]],[v.encode() for v in values[:8]])
        elif op=='HGETALL':
            run(['HGETALL',k],[v.encode() for v in pairs])
        else:
            run(['HINCRBY',k,fields[0],1],100001)
            run(['HINCRBY',k,fields[0],-1],100000)
        checks.extend([(['HLEN',k],128),(['HGET',k,fields[0]],values[0].encode())])
    elif op in ('LRANGE','queue'):
        put(['RPUSH',k,*([VALUE]*1024)],1024)
        if op=='LRANGE':
            run([op,k,0,31],[VALUE.encode()]*32)
        else:
            run(['LPUSH',k,VALUE],1025)
            run(['RPOP',k],VALUE.encode())
        checks.extend([(['LLEN',k],1024),(['LINDEX',k,-1],VALUE.encode())])
    elif op in ('SADD','SISMEMBER','SINTER'):
        put(['SADD',k,*range(1024)],1024)
        if op=='SADD':
            run(['SADD',k,1024],1)
            run(['SREM',k,1024],1,False)
        elif op=='SISMEMBER':
            run([op,k,512],1)
        else:
            put(['SADD',k+'b',*range(992,2016)],1024)
            run([op,k,k+'b'],[str(v).encode() for v in range(992,1024)])
            checks.append((['SCARD',k+'b'],1024))
        checks.append((['SCARD',k],1024))
    else:
        require(op in ('ZADD','ZINCRBY','ZRANGE','ZREVRANK','leaderboard'),'unknown workload')
        members = [f'm{n:04}' for n in range(1024)]
        put(['ZADD',k,*(a for pair in enumerate(members) for a in pair)],1024)
        top = members[-1]
        if op=='ZADD':
            run(['ZADD',k,1024,top],0)
            run(['ZADD',k,1023,top],0)
        elif op=='ZINCRBY':
            run(['ZINCRBY',k,1,top],b'1024')
            run(['ZINCRBY',k,-1,top],b'1023')
        elif op=='ZRANGE':
            run([op,k,-32,-1],[x.encode() for x in members[-32:]])
        elif op=='ZREVRANK':
            run([op,k,members[512]],511)
        else:
            for _ in range(3):
                run(['ZINCRBY',k,1,top],b'1024')
                run(['ZINCRBY',k,-1,top],b'1023')
                run(['ZRANGE',k,-10,-1],[x.encode() for x in members[-10:]])
            run(['ZREVRANK',k,top],0)
        checks.extend([(['ZCARD',k],1024),(['ZSCORE',k,top],b'1023')])
    return setup,cycle,checks


def wire(value):
    if isinstance(value,Simple):
        return b'+'+value+b'\r\n'
    if type(value) is int:
        return b':%d\r\n'%value
    if isinstance(value,list):
        return pack(value)
    return b'$%d\r\n'%len(value)+value+b'\r\n'


def definition(op):
    setup, cycle, checks = script(op,0)
    payload = [[pack(cmd).hex(),wire(reply).hex(),measured]
               for cmd,reply,measured in cycle]
    return dict(setup=[(pack(c).hex(),wire(v).hex()) for c,v in setup],
                cycle=payload,checks=[(pack(c).hex(),wire(v).hex()) for c,v in checks])


def workloads(cores, clients):
    result = []
    for op in OPS:
        _,cycle,_=script(op,0)
        result.append(dict(name=f'cpu{cores}-extended-{op}-c{clients}-p1',op=op,
            family='extended', cores=cores, keys=clients, threads=clients, pipeline=1, seconds=2,
            commands=[cmd[0] for cmd,_,score in cycle if score],
            cycle=[cmd[0] for cmd,_,_ in cycle],
            definition=hashlib.sha256(canonical(definition(op))).hexdigest()))
    return result


def probe_steps(op,index=0):
    setup,cycle,checks=script(op,index)
    yield from setup
    for i,(cmd,reply,_) in enumerate(cycle):
        yield cmd,reply
        if i:
            continue
        k=cmd[1]
        if op in ('SET-NX-EX','EXPIRE'):
            yield ['TTL',k],range(115,121)
            if op=='SET-NX-EX':
                yield cmd,None
                yield ['GET',k],VALUE.encode()
        elif op in ('GETDEL','DEL'):
            yield ['EXISTS',k],0
        elif op=='MSET':
            for key in cmd[1::2]:
                yield ['GET',key],OTHER.encode()
        elif op=='HSET':
            yield ['HGET',k,cmd[2]],cmd[3].encode()
        elif op in ('ZADD','ZINCRBY','leaderboard'):
            yield ['ZSCORE',k,cmd[-1]],b'1024'
    yield from checks


def probe(port, op, index=0):
    """Differentiate an explicit unsupported command from a broken implementation."""
    with socket.create_connection(('127.0.0.1',port),timeout=5) as sock, sock.makefile('rb') as f:
        for cmd,expected in probe_steps(op,index):
            sock.sendall(pack(cmd))
            got=read(f)
            if isinstance(got,ReplyError) and re.search(
                    r'unknown command|unsupported command|not implemented|command not supported',str(got),re.I):
                return cmd[0]
            if isinstance(expected,range):
                require(type(got) is int and got in expected,'wrong expiry')
                continue
            if cmd[0] in ('SINTER','HGETALL') and isinstance(got,list):
                width=2 if cmd[0]=='HGETALL' else 1
                def groups(xs):
                    return sorted(xs[i:i+width] for i in range(0,len(xs),width))
                got,expected=groups(got),groups(expected)
            require(type(got) is type(expected) and got==expected, 'invalid probe reply: '+cmd[0])
    return None


def prepare_cached(cache,case,path,batch):
    # A committed checkpoint renames the staging directory. Never retain a path
    # into a previous window, nor reuse the server state or any replies.
    key=(case['name'],'cycle')
    if key in cache:
        program,checks=cache[key]
        batch('setup',())
        path.write_bytes(program)
    else:
        checks=prepare(case,path,batch)
        cache[key]=(path.read_bytes(),checks)
    return checks


def prepare(case, path, batch):
    tasks = [script(case['op'],i) for i in range(case['threads'])]
    batch('setup',(pair for setup,_,_ in tasks for pair in setup))
    with path.open('w',encoding='ascii',newline='\n') as f:
        for _,cycle,_ in tasks:
            for cmd,value,score in cycle:
                mode={'HGETALL':2,'SINTER':1}.get(cmd[0],0)
                print(int(score),mode,pack(cmd).hex(),wire(value).hex(),file=f)
    return [pair for _,_,checks in tasks for pair in checks]


def stats(raw,case,duration,*,warmup_limit=None):
    count=raw['count']
    hist=raw['histogram']
    elapsed=raw['elapsed_ns']/1e9
    require(duration<=elapsed<=(warmup_limit or duration*1.1+.05) and raw['clients']==case['threads']
            and raw['cycles']>=raw['clients'] and count==raw['cycles']*len(case['commands'])
            and raw['requests']==raw['cycles']*len(case['cycle']), 'incomplete cycles')
    require(hist and all(type(t) is int and type(n) is int and t>=0 and n>0 for t,n in hist)
            and sum(n for t,n in hist)==count and all(a[0]<b[0] for a,b in zip(hist,hist[1:])),
            'invalid latency distribution')
    def pct(p):
        total=0
        for t,n in hist:
            total+=n
            if total*1000>=count*p:
                return t
    return dict(count=count,ops_s=count/elapsed,elapsed=elapsed,p50_us=pct(500),
                p99_us=pct(990),p999_us=pct(999))
