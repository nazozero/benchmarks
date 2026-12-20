"""Freeze, run and independently replay one same-host campaign."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import platform
import subprocess
import time
import traceback

from correctness.features import arguments, modules, verify_files
from measure import cpu_groups, require, window
from suite import COMPACT_SETTLE, COMPACT_WARMUP, CLIENT, ROOT, canonical, digest, order, suite


def write(path, obj):
    with path.open('xb') as f:
        f.write(canonical(obj)+b'\n')


def source():
    files = [*ROOT.glob('*.py'), ROOT/'correctness/features.py', ROOT/'correctness/wire.py']
    return {str(p.relative_to(ROOT)): digest(p) for p in files}


def host(cpus):
    cpu = Path('/sys/devices/system/cpu')
    return dict(kernel=platform.uname()._asdict(), cpu=next(line for line in
                Path('/proc/cpuinfo').read_text().splitlines() if line.startswith(('model name', 'Hardware'))),
                boot=Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
                topology={str(i): (cpu/f'cpu{i}/topology/thread_siblings_list').read_text().strip()
                          for i in cpus},
                quota={str(g): (g/'cpu.max').read_text().strip() for g in cpu_groups()
                       if (g/'cpu.max').is_file()},
                ram=Path('/proc/meminfo').read_text().splitlines()[0])


def configure_features(name, engine, minimal):
    argv = engine['argv']
    adapter = engine.get('adapter', name).lower()
    if '--loadmodule' in argv:
        raise ValueError('declare modules in module_dir or modules so they are pinned')
    manifest = modules(argv[0], adapter, engine.get('module_dir'), engine.get('modules', []), minimal)
    argv.extend(arguments(manifest))
    engine['module_hashes'] = manifest
    engine['feature_scope'] = 'minimal' if minimal else 'full-without-lua'
    if minimal:
        return
    binary = Path(argv[0]).name
    if binary in ('redis-server', 'valkey-server', 'nazo-state-server', 'kividb'):
        adapter = binary.removesuffix('-server')
    if adapter in ('redis', 'valkey', 'nazo', 'nazostate', 'nazo-state', 'kividb'):
        required = ['BF.RESERVE', 'FT.CREATE', 'JSON.SET']
        if adapter != 'valkey':
            required.extend(['TS.CREATE', 'VADD'])
        engine['required_commands'] = sorted(set(required + engine.get('required_commands', [])))


def freeze(cfg, draft=False):
    cfg = json.loads(canonical(cfg))
    smoke = cfg['profile'] == 'smoke'
    if cfg['profile'] == 'compact':
        require(cfg['contract'] == 'memory', 'compact requires memory')
    cases = suite(cfg['profile'])
    require(cases and len({c['name'] for c in cases}) == len(cases), 'missing or duplicate workloads')
    client = cfg['client_cpus']
    cpus = client + cfg['server_cpus']
    require(len(set(cpus)) == len(cpus) and set(cpus) <= os.sched_getaffinity(0)
            and cfg['server_cpus'] and len(client) >= max(c['threads'] for c in cases), 'CPU budget')
    machine = host(cpus)
    if not smoke:
        require(len(set(machine['topology'].values())) == len(cpus), 'SMT siblings overlap')
        require(all(q.split()[0] == 'max' for q in machine['quota'].values()), 'CPU quota')
    require(Path(cfg['disk']).is_absolute() and Path(cfg['disk']).is_dir(), 'absolute data root')
    require(Path(cfg['client']).is_absolute(), 'absolute client path')
    cfg['client_sha256'] = digest(cfg['client'])
    cfg['client_revision'] = CLIENT
    cfg['client_version'] = subprocess.check_output([cfg['client'], '--version'],
                                                     stderr=subprocess.STDOUT, text=True)
    engines = cfg['engines']
    require(len(engines) >= 2 and cfg['control'] in engines and 'AA' not in engines, 'control')
    require(cfg['contract'] in ('memory', 'no', 'everysec', 'always'), 'contract')
    for name, engine in engines.items():
        argv = engine['argv']
        require(name.isidentifier() and name.isascii() and
                name not in ('failed', 'smoke', 'noisy', 'client_or_window', 'insufficient', 'unresolved')
                and engine['version'] and
                Path(argv[0]).is_absolute() and '{port}' in ' '.join(argv), 'engine identity')
        configure_features(name, engine, cfg.get('minimal', False))
        engine['sha256'] = digest(argv[0])
    if draft:
        return dict(engines=engines, client_sha256=cfg['client_sha256'], client_revision=CLIENT,
                    contract=cfg['contract'], reviewer='', host_isolation='', client_capacity='',
                    build_parity='', ack_boundary='', visibility='', flush_policy='', eviction='', traces='')
    if not smoke:
        require(len({e['sha256'] for e in engines.values()}) == len(engines), 'duplicate binaries')
        # Evidence is reviewed externally. Bind it to the exact binaries and launch options.
        evidence = json.loads(Path(cfg.pop('review')).read_bytes())
        require(evidence['engines'] == engines and evidence['contract'] == cfg['contract']
                and evidence['client_sha256'] == cfg['client_sha256']
                and evidence['client_revision'] == CLIENT, 'evidence mismatch')
        for key in ('reviewer', 'host_isolation', 'client_capacity', 'build_parity',
                    'ack_boundary', 'visibility', 'flush_policy', 'eviction', 'traces'):
            require(isinstance(evidence[key], str) and evidence[key].strip(), 'missing '+key)
        cfg['review'] = evidence
    cfg.update(host=machine, source=source(), cases=cases, warmup=1 if smoke else 5,
               settle=.1 if smoke else 2)
    if cfg['profile'] == 'compact':
        cfg.update(warmup=COMPACT_WARMUP, settle=COMPACT_SETTLE)
    if smoke:
        cfg['rounds'] = 2*(len(engines)+1)
    cfg['schedule'] = {c['name']: order([*engines, 'AA'], cfg['rounds'],
                       [cfg['seed'], c['name']]) for c in cases}
    if smoke:
        cfg['schedule'] = {k: v[:1] for k, v in cfg['schedule'].items()}
    return cfg


def windows(plan):
    for r in range(len(next(iter(plan['schedule'].values())))):
        for i, case in enumerate(plan['cases']):
            arms = plan['schedule'][case['name']][r]
            for pos, name in enumerate(arms):
                arm = plan['control'] if name == 'AA' else name
                yield f'{r+1:03}-{i:03}-{pos:02}', case, arm, dict(
                    case=case['name'], round=r+1, position=pos+1, arm=name)


def inventory(root):
    return {str(p.relative_to(root)): digest(p) for p in root.rglob('*')
            if p.is_file() and p != root/'SHA256.json'}


def run(path, checksum, out):
    require(digest(path) == checksum, 'plan hash changed')
    plan = json.loads(path.read_bytes())
    require(plan['source'] == source() and plan['host'] == host(plan['client_cpus']+plan['server_cpus']),
            'tool or host changed')
    require(digest(plan['client']) == plan['client_sha256'], 'client changed')
    for engine in plan['engines'].values():
        verify_files(engine['module_hashes'])
    if plan['profile'] != 'smoke':
        require(plan.get('review', {}).get('engines') == plan['engines'], 'unreviewed binaries')
    out.mkdir(parents=True, exist_ok=False)
    (out/'plan.json').write_bytes(path.read_bytes())
    for ident, case, arm, meta in windows(plan):
        folder = out/ident
        folder.mkdir()
        row = dict(meta, started_ns=time.time_ns())
        try:
            row.update(window(plan, plan['engines'][arm], case, folder))
        except Exception:
            row['failure'] = traceback.format_exc()
        row['ended_ns'] = time.time_ns()
        write(folder/'receipt.json', row)
        print(ident, meta['case'], meta['arm'], row.get('failure', 'ok'), flush=True)
    for engine in plan['engines'].values():
        verify_files(engine['module_hashes'])
    write(out/'SHA256.json', inventory(out))
    print('receipts sha256', digest(out/'SHA256.json'))


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest='task', required=True)
    for task in ('review', 'freeze', 'run', 'report'):
        cmd = sub.add_parser(task)
        cmd.add_argument('input', type=Path)
        cmd.add_argument('output', type=Path)
        if task in ('run', 'report'):
            cmd.add_argument('--sha256', required=True)
    args = ap.parse_args()
    if args.task in ('review', 'freeze'):
        write(args.output, freeze(json.loads(args.input.read_bytes()), args.task == 'review'))
        print(digest(args.output))
    elif args.task == 'run':
        with open('/tmp/nazo-resp-benchmark.lock', 'a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            run(args.input, args.sha256, args.output.resolve())
    else:
        from report import report
        report(args.input.resolve(), args.sha256, args.output.resolve())
