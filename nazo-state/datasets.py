"""Size matched RESP working sets from the server CPU allocation."""
from pathlib import Path
import json
import re

import hardware
from measure import controller_groups, launch, require, stop, wait_exit

RUST = Path(__file__).with_name('dataset.rs')
MIB = 1 << 20


def cache_bytes(cpu):
    for node in Path(f'/sys/devices/system/cpu/cpu{cpu}/cache').glob('index*'):
        if hardware.read(node/'level') != '3' or hardware.read(node/'type') not in ('Unified','Data'):
            continue
        shared = hardware.read(node/'shared_cpu_list')
        m = re.fullmatch(r'(\d+)([KMG]?)B?', hardware.read(node/'size').upper())
        if shared and m:
            return shared, int(m[1]) << (10 * ('','K','M','G').index(m[2]))
    return '', 0


def headroom():
    limits = []
    try:
        for root in controller_groups('memory'):
            for cap,usage in [('memory.max','memory.current'),('memory.high','memory.current'),
                              ('memory.limit_in_bytes','memory.usage_in_bytes')]:
                value = hardware.read(root/cap)
                if value.isdigit():
                    used = hardware.read(root/usage)
                    limits.append(max(0,int(value)-int(used)) if used.isdigit() else 0)
    except (ValueError, StopIteration, RuntimeError):
        pass
    return limits


def capture(machine):
    return dict(l3=[list(cache_bytes(c)) for c in machine['server']], remaining=headroom())


def sizes(machine, facts):
    require(len(facts['l3'])==len(machine['server']),
            'missing server cache topology')
    domains = dict(facts['l3'])
    require(all(domains[group]==size for group,size in facts['l3']), 'inconsistent L3 size')
    if not domains or '' in domains or min(domains.values())<=0:
        return dict(skipped='L3 unavailable')
    total = sum(domains.values())
    available = min(machine['before']['memory'].get('MemAvailable',0), machine['limit'] or machine['ram'],
                    *facts['remaining'])
    # Leave space for engine overhead, the OS, clients and allocator fragmentation.
    target = max(1024*MIB, 8*total)
    budget = min(available//4, 1 << (target-1).bit_length())
    large = 1 << (budget.bit_length()-1) if budget>0 else 0
    if large < max(4*total, 64*MIB):
        return dict(skipped='insufficient memory',l3_bytes=total,available=available)
    small = min(4*MIB, min(domains.values())//8)
    if small < 128*1024:
        return dict(skipped='L3 too small')
    return dict(l3_bytes=total,available=available,small=1 << (small.bit_length()-1),
                large=large)


def workloads(cores, size):
    if 'skipped' in size:
        return []
    result = []
    for op in ('GET','MIX','HOT'):
        for tier in ('small','large'):
            keys = size[tier]//1024
            commands = ['GET']*19+['SET'] if op=='MIX' else ['GET']
            result.append(dict(name=f'cpu{cores}-dataset-{tier}-{op}-{keys}-c128-p1',
                family='dataset',cores=cores,keys=keys,threads=128,pipeline=1,seconds=2,
                commands=commands,cycle=commands,op=op,tier=tier,value_bytes=1024,
                distribution='zipf-1' if op=='HOT' else 'uniform',seed=2026))
    return result


def bulk_settings(client):
    return dict(workers=min(8,len(client)),depth=256)


def check_transfer(case, phase, data):
    require(data['checked']==case['keys'] and data['elapsed_ns']>0 and
            all(data[k]==v for k,v in case['bulk'].items()), 'incomplete dataset '+phase)
    if phase=='preload':
        require(data['changed']==0,'unexpected preload changes')


def transfer(plan, case, port, folder, out, phase):
    cmd=[plan['dataset_client'],str(port),'0',str(case['bulk']['workers']),
         str(case['keys']),case['op'],str(case['seed']),phase]
    (out/(phase+'.argv')).write_text(json.dumps(cmd))
    dest=out/(phase+'.json')
    with dest.open('wb') as trace:
        proc=launch(cmd,plan['client_cpus'],folder,trace)
        try:
            require(wait_exit(proc,900)==0, 'dataset '+phase+' failed')
        finally:
            if proc.poll() is None:
                stop(proc)
    data=json.loads(dest.read_bytes())
    check_transfer(case,phase,data)
    return data


def verify_changes(case,count,changed):
    require(0 < changed <= min(case['keys'],count//20) if case['op']=='MIX' else changed==0,
            'invalid dataset overwrite count')
