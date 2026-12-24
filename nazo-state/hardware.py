"""Allowlisted Linux hardware facts. Never collect host names, device IDs or mount paths."""
from collections import Counter
import os
from pathlib import Path
import platform
import subprocess

from measure import controller_groups


def read(path):
    try:
        return path.read_text().strip()
    except OSError:
        return ''


def modules():
    try:
        text = subprocess.check_output(['dmidecode','--type','17'],stderr=subprocess.DEVNULL,
                                       timeout=4,env={**os.environ,'LC_ALL':'C'},text=True,errors='replace')
    except (OSError,subprocess.SubprocessError):
        return []
    counts = Counter()
    for block in text.split('Memory Device\n')[1:]:
        fields = {}
        for line in block.splitlines():
            key,_,value = line.strip().partition(': ')
            if key in ('Size','Manufacturer','Type','Speed','Configured Memory Speed','Part Number'):
                fields[key] = value
        if fields.get('Size') not in (None,'Unknown','No Module Installed','0 MB'):
            counts[tuple(sorted(fields.items()))] += 1
    return [dict(info,count=n) for info,n in sorted(counts.items())]


def memory_limit():
    limits = []
    try:
        for root in controller_groups('memory'):
            value = read(root/'memory.max') or read(root/'memory.limit_in_bytes')
            if value.isdigit() and int(value)<2**60:
                limits.append(int(value))
    except (OSError,ValueError,StopIteration,RuntimeError):
        pass
    return min(limits,default=None)


def storage(path):
    dev = os.stat(path).st_dev
    fs = os.statvfs(path)
    kind = next((line.split(' - ')[1].split()[0] for line in
                 Path('/proc/self/mountinfo').read_text().splitlines()
                 if line.split()[2]==f'{os.major(dev)}:{os.minor(dev)}'),None)
    devices = []
    seen = set()
    def visit(node):
        node = node.resolve()
        if (node/'partition').exists():
            node = node.parent
        if node in seen or not node.exists():
            return
        seen.add(node)
        children = list((node/'slaves').glob('*'))
        for child in children:
            visit(child)
        if not children:
            size = read(node/'size')
            devices.append(dict(model=read(node/'device/model') or None,
                                bytes=int(size)*512 if size.isdigit() else None,
                                rotational=read(node/'queue/rotational') or None,
                                scheduler=read(node/'queue/scheduler'),
                                logical_block=read(node/'queue/logical_block_size'),
                                physical_block=read(node/'queue/physical_block_size')))
    visit(Path(f'/sys/dev/block/{os.major(dev)}:{os.minor(dev)}'))
    return dict(filesystem=kind,bytes=fs.f_blocks*fs.f_frsize,devices=devices)


def collect(plan):
    allowed = sorted(os.sched_getaffinity(0))
    cpu = Path('/sys/devices/system/cpu')
    def topology(i,key):
        return read(cpu/f'cpu{i}/topology'/key)
    siblings = [topology(i,'thread_siblings_list') for i in allowed]
    packages = {topology(i,'physical_package_id') for i in allowed}-{ '', '-1'}
    return dict(details=details(allowed),cpu=plan['host']['cpu'].split(':',1)[-1].strip(),arch=platform.machine(),
                kernel=platform.release(),logical=os.cpu_count(),allowed=len(allowed),
                physical=len(set(siblings)) if all(siblings) else None,packages=len(packages) or None,
                effective=len(plan['server_cpus'])+len(plan['client_cpus']),
                server=plan['server_cpus'],client=plan['client_cpus'],
                quota=sorted(set(plan['host']['quota'].values())),
                ram=int(plan['host']['ram'].split()[1])*1024,limit=memory_limit(),modules=modules(),
                storage=storage(plan['disk']))

def snapshot():
    mem = {}
    for line in Path('/proc/meminfo').read_text().splitlines():
        key,_,v = line.partition(':')
        if key in ('MemTotal','MemFree','MemAvailable','Buffers','Cached','Dirty','Writeback',
                   'SwapTotal','SwapFree','SwapCached','CommitLimit','Committed_AS','AnonPages',
                   'Mapped','Slab','PageTables','AnonHugePages','Hugepagesize','VmallocTotal',
                   'VmallocUsed','Shmem','SReclaimable','Unevictable'):
            mem[key] = int(v.split()[0])*1024
    mem['SwapUsed'] = mem['SwapTotal']-mem['SwapFree']
    counters = {k:int(v) for k,v in (line.split() for line in read(Path('/proc/vmstat')).splitlines())
                if k in ('pswpin','pswpout','pgmajfault','oom_kill','pgfault','compact_stall')}
    group = {}
    try:
        root = next(controller_groups('memory'))
        for k in ('memory.current','memory.swap.current','memory.swap.max','memory.high',
                  'memory.usage_in_bytes','memory.memsw.usage_in_bytes','memory.memsw.limit_in_bytes'):
            val = read(root/k)
            if val:
                group[k] = int(val) if val.isdigit() else val
    except (OSError,ValueError,StopIteration,RuntimeError):
        pass
    return dict(memory=mem,counters=counters,cgroup=group,
                load=read(Path('/proc/loadavg')).split()[:3],
                pressure={k:read(Path('/proc/pressure')/k).splitlines() for k in ('cpu','io','memory')})


def details(allowed):
    sys = Path('/sys/devices/system')
    first = sys/f'cpu/cpu{allowed[0]}'
    caches = []
    for node in sorted((first/'cache').glob('index*')):
        caches.append({k:read(node/k) for k in ('level','type','size','coherency_line_size','shared_cpu_list')})
    vm = {k:read(Path('/proc/sys/vm')/k) for k in ('swappiness','overcommit_memory','overcommit_ratio',
          'overcommit_kbytes','dirty_ratio','dirty_background_ratio','max_map_count','zone_reclaim_mode')}
    vm.update(page_size=os.sysconf('SC_PAGE_SIZE'),
              thp=read(Path('/sys/kernel/mm/transparent_hugepage/enabled')),
              defrag=read(Path('/sys/kernel/mm/transparent_hugepage/defrag')),
              numa_balancing=read(Path('/proc/sys/kernel/numa_balancing')))
    info = read(Path('/proc/cpuinfo')).split('\n\n')[0]
    fields = {k.strip():v.strip() for k,v in (s.split(':',1) for s in info.splitlines() if ':' in s)}
    freq = {k:sorted({read(sys/f'cpu/cpu{i}/cpufreq'/k) for i in allowed}-{''})
            for k in ('scaling_driver','scaling_governor','scaling_min_freq','scaling_max_freq')}
    return dict(cache=caches,vm=vm,frequency=freq, flags=fields.get('flags',fields.get('Features','')),
                cpu_info={k:fields[k] for k in ('vendor_id','cpu family','model','stepping','microcode',
                          'CPU implementer','CPU part') if k in fields},
                numa={node.name:read(node/'cpulist') for node in sorted((sys/'node').glob('node[0-9]*'))},
                smt=read(sys/'cpu/smt/active'),loopback_mtu=read(Path('/sys/class/net/lo/mtu')),
                max_connections=read(Path('/proc/sys/net/core/somaxconn')),
                os=platform.freedesktop_os_release().get('PRETTY_NAME') if Path('/etc/os-release').exists() else '')
