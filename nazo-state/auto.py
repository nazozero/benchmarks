"""Discover installed engines and preview the campaign. Only --run starts it."""
import argparse
import json
from pathlib import Path
import shutil
import tempfile
import time

import attest
import audit
import pilot
import distribution
import bench
import replay
import publication
import two_hour as timed
from report import report
from suite import digest

BIND = ['--bind', '127.0.0.1', '--port', '{port}']
MEMORY = BIND + ['--save', '', '--appendonly', 'no']
THREADED = BIND + ['--dir', '{dir}', '--threads', '{cores}']
COMMANDS = {
    'nazo': (['nazo-state-server'], ['127.0.0.1:{port}', '128']),
    'redis': (['redis-server'], MEMORY),
    'valkey': (['valkey-server'], MEMORY),
    'kevy': (['kevy', 'kevy-server'], THREADED + ['--no-aof']),
    'kividb': (['kividb'], THREADED + ['--update-check', 'no']),
    'dragonfly': (['dragonfly', 'dragonfly-x86_64', 'dragonfly-aarch64'],
                  ['--bind=127.0.0.1', '--port={port}', '--proactor_threads={cores}',
                   '--version_check=false', '--logtostderr', '--dbfilename=']),
    'keydb': (['keydb-server'], MEMORY + ['--server-threads', '{cores}']),
    'garnet': (['GarnetServer'], BIND),
}


def config(services=None):
    missing = []

    def locate(names):
        for name in names:
            path = shutil.which(name)
            if path:
                return str(Path(path).absolute())
        missing.append(names[0])
        return names[0]

    cfg = dict(profile=timed.PROFILE, contract='memory', minimal=True, automatic=True,
               seed=2026,
               disk=tempfile.gettempdir(), client=locate(['memtier_benchmark']), engines={})
    if services is None:
        services = {key:key for key, (names, _) in COMMANDS.items() if any(shutil.which(n) for n in names)}
    if not isinstance(services, dict):
        raise ValueError('services must map labels to preset names or argv arrays')
    for name, spec in services.items():
        if not name.isascii() or not name.isidentifier() or name in ('AA','AA2'):
            raise ValueError(f'invalid service label: {name}')
        if isinstance(spec, str) and spec in COMMANDS:
            names, args = COMMANDS[spec]
        elif (isinstance(spec,list) and spec and all(isinstance(v,str) for v in spec)
              and '{port}' in ' '.join(spec[1:])):
            names, args = spec[:1], spec[1:]
        else:
            raise ValueError(f'{name}: expected preset or argv with {{port}}')
        cfg['engines'][name] = dict(argv=[locate(names), *args], project=spec if isinstance(spec,str) else None)
    return cfg, missing


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', type=Path, metavar='NEW_DIRECTORY')
    parser.add_argument('--publish',action='store_true',help='submit verified results to origin/gh-pages')
    parser.add_argument('--offline', action='store_true', help='disable public release lookups and FreeTSA')
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument('--services', type=Path, help='JSON mapping from service labels to presets or argv')
    selection.add_argument('--preset', nargs='+', choices=sorted(COMMANDS))
    parser.add_argument('--scope', choices=['auto','kv','full'], default='auto')
    parser.add_argument('--incremental', action='store_true', help='verify and reuse compatible measurements')
    parser.add_argument('--history', type=Path, help='local gh-pages checkout or resp/measurements directory')
    parser.add_argument('--previous', type=Path, action='append', default=[], help='completed incremental run')
    parser.add_argument('--split',type=Path,help='preview and write two balanced --services files')
    parser.add_argument('--fixed',action='store_true',help='full single-service fleet member')
    parser.add_argument('--scaling', action='store_true', help='incremental 128-client CPU scaling and pipeline comparisons')
    args = parser.parse_args()
    if args.scaling and (not args.incremental or args.fixed):
        parser.error('--scaling requires --incremental without --fixed')
    if args.fixed and (not args.incremental or args.split or args.previous or args.services or len(args.preset or [])!=1):
        parser.error('--fixed requires --incremental and one --preset service')
    if args.split and (not args.incremental or args.run):
        parser.error('--split requires an incremental preview')
    if args.incremental:
        if args.publish or args.offline or args.scope=='kv':
            parser.error('incremental requires full scope and timestamps; no direct public upload')
    elif args.history or args.previous:
        parser.error('history options require --incremental')
    if args.publish and (args.offline or not args.run):
        parser.error('--publish requires --run and online verification')
    services = None
    if args.services:
        services = json.loads(args.services.read_bytes())
        if not services:
            parser.error('empty service list')
    elif args.preset:
        services = {name:name for name in args.preset}
    cfg, missing = config(services)
    cfg['requested_scope'] = args.scope
    if not cfg['engines']:
        parser.error('no preset executables found in PATH; specify --services or --preset')
    if args.incremental:
        import incremental
        if args.fixed or args.scaling:
            cfg['disk']=str(Path.cwd())
        incremental.execute(args,cfg,missing)
        return
    cfg.update(timed.discover())
    try:
        cfg.update(timed.protocol(cfg))
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(dict(services=list(cfg['engines']), rounds=cfg['rounds'], scope=cfg['scope'],
                          controls=[cfg[k] for k in ('control','control2') if k in cfg],
                          server=cfg['server_cpus'], client=cfg['client_cpus'],
                          tiers=timed.tiers(len(cfg['server_cpus'])), missing=missing,
                          **cfg['budget']), indent=2), flush=True)
    if not args.run:
        return
    if args.run and len(cfg['server_cpus'])<2 and len(cfg['engines'])==8 and args.scope=='full':
        parser.error('full eight-service matrix requires at least four physical cores')
    if missing:
        parser.error('missing executables in PATH: '+', '.join(missing))
    root = args.run.resolve()
    with open('/tmp/nazo-resp-benchmark.lock', 'a') as lock:
        import fcntl
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        root.mkdir(parents=True)
        try:
            start = time.monotonic()
            with timed.deadline():
                private = attest.keys(root)
                plan = bench.freeze(cfg)
                for name, engine in plan['engines'].items():
                    origin = distribution.identify(engine['project'],engine['argv'][0],
                                                   engine['sha256'],not args.offline)
                    if origin:
                        engine.update(origin=origin,version=origin['version'])
                plan['client_origin'] = distribution.identify('memtier',plan['client'],
                                                               plan['client_sha256'],not args.offline)
                plan['signer_sha256'] = digest(root/'signer.pem')
                plan['timestamp_requested'] = not args.offline
                plan['pilot'] = pilot.collect(plan, root/'pilot', start)
                plan['pilot_inventory'] = bench.inventory(root/'pilot')
                plan.update(timed.protocol(plan))
                plan['review']['protocol_sha256'] = timed.binding(plan)
                timed.validate(plan)
                print('selected',plan['scope'],plan['selection'],plan['scope_reason'],flush=True)
                bench.write(root/'plan.json', plan)
                checksum = digest(root/'plan.json')
                replay.snapshot(root, plan)
                print('plan timestamp',attest.sign(root/'plan.json',private,not args.offline,imprint=audit.imprint(plan,checksum)),flush=True)
                print('plan sha256', checksum, flush=True)
                bench.run(root/'plan.json', checksum, root/'raw')
            remaining = timed.LIMIT - 15 - (time.monotonic()-start)
            if remaining <= 0:
                raise timed.Deadline('no reporting budget')
            with timed.deadline(remaining):
                report(root/'raw', checksum, root/'report')
                replay.seal(root, checksum)
                status = attest.sign(root/'COMPLETE.json',private,not args.offline)
                print('result timestamp',status,flush=True)
                checked = replay.verify(root,checksum,digest(root/'COMPLETE.json'),initial=True)
                publication.finish(root,private,checked)
                state = 'VERIFIED' if checked['publishable'] else 'MISSING_TIMESTAMP'
                bench.write(root/'status.json',dict(state=state,publishable=checked['publishable']))
                print(state,'report',root/'report/index.html',flush=True)
        except BaseException as exc:
            if (root/'public').is_dir():
                (root/'public').rename(root/'withheld')
            state = 'INVALID' if isinstance(exc,ValueError) else 'INCOMPLETE'
            (root/'INCOMPLETE').write_text(state)
            (root/'status.json').write_bytes(json.dumps(dict(state=state)).encode())
            raise
    if args.publish:
        publication.submit(root/'public')


if __name__ == '__main__':
    main()
