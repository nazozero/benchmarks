"""Cache deterministic RESP requests only. Never cache server state or replies."""
import json
from pathlib import Path
import struct

import extended
from measure import START, launch, require, stop, wait_exit
from correctness.wire import pack

RUST=Path(__file__).with_suffix('.rs')


def compile_rows(path,rows):
    commands=bytearray()
    checks=bytearray()
    count=n=replies=0
    with path.open('wb') as stream:
        def flush():
            stream.write(struct.pack('<III',len(commands),replies,n))
            stream.write(commands)
            stream.write(checks)
            commands.clear()
            checks.clear()
        for cmd,expected in rows:
            commands.extend(pack(cmd))
            mode=0
            if expected is None:
                mode=2
                data=extended.wire(str(START).encode())
            elif isinstance(expected,tuple):
                mode=1
                first,second=map(extended.wire,expected)
                require(len(first)==len(second),'unequal overwrite sizes')
                data=first+second
            elif expected==b'OK':
                data=b'+OK\r\n'
            else:
                data=extended.wire(expected)
            width=len(data)//(2 if mode==1 else 1)
            checks.extend(struct.pack('<BI',mode,width))
            checks.extend(data)
            replies+=width
            count+=1
            n+=1
            if n==256 or len(commands)>=1048576:
                flush()
                n=replies=0
        if n:
            flush()
    return count


def run(plan,port,case,folder,out,phase,rows):
    key=(case['name'],phase)
    cache=plan['prep_cache']
    if key not in cache:
        file=Path(plan['prep_client']).parent/f'batch-{len(cache)}'
        cache[key]=file,compile_rows(file,rows)
    file,count=cache[key]
    if not count:
        return 0
    dest=out/(phase+'.log')
    with dest.open('wb') as trace:
        proc=launch([plan['prep_client'],str(port),str(file)],plan['client_cpus'],folder,trace)
        try:
            require(wait_exit(proc,120)==0,'failed '+phase)
        finally:
            if proc.poll() is None:
                stop(proc)
    actual,total=json.loads(dest.read_bytes())
    require(actual==count,'incomplete '+phase)
    return total
