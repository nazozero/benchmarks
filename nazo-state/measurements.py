"""Display archived observations independently of eligibility for paired claims."""
import csv
import json
import shutil
from html import escape
from pathlib import Path
from statistics import median, quantiles

import attest
import publication
from bench import windows
from measure import require
from report import observation
from suite import digest

# Pin the exact private-review receipts. New batches need explicit review.
BATCHES = {
    'A48': '0314704a4140fb3c8dd9767fb1bad8217e89401fd23772dd78e6b5e41f8d7941',
    'B48': '3dc5a3efdb7a4d0bbd2159b6ed70d65ffbe37bbc417b3f42d631873a1d8b36c7',
    'N48': 'bbb0f2a0967ee86cd9124c2953b53989aa8fb269a22945cbd2f472481274b1ef',
}
BUILDS = {'redis': '8.12.2 *', 'valkey': '9.2.2 *', 'keydb': '6.3.4 *'}
FILES = ('protocol.json', 'observations.json', 'quality.json', 'pairs.csv',
         'decisions.csv', 'origins.csv')


def verify(folder):
    batch = folder.name
    require(digest(folder/'COMPLETE.json') == BATCHES[batch], 'unreviewed batch')
    manifest = publication.read(folder/'COMPLETE.json')
    require(manifest['kind'] == 'performance' and not manifest['eligible'], 'wrong scope')
    checked = publication.status(folder, manifest, recomputed=True)
    require(checked['plan_timestamp'] and checked['result_timestamp'], 'timestamps required')
    attest.verify_local(folder/'verification.json')
    # The three pinned receipts predate separation of publication and statistics.
    # Verify their original signatures above, then compare all evidence fields.
    saved = publication.read(folder/'verification.json')
    saved.pop('state', None)
    require(checked == saved, 'verification changed')
    report = folder/'report'
    for name in FILES:
        require(digest(report/name) == manifest['reports'][name], 'changed file: '+name)
    require(digest(report/'protocol.json') == manifest['protocol_sha256'], 'plan changed')
    plan = publication.read(report/'protocol.json')
    data = publication.read(report/'observations.json')
    require(plan['rounds'] == 12 and len(plan['cases']) == 19, 'partial matrix')
    previous = manifest['started_ns']
    groups = {}
    with (report/'pairs.csv').open(encoding='utf8', newline='') as stream:
        for (_, case, name, meta), proof, saved in zip(
                windows(plan), data['windows'], csv.DictReader(stream), strict=True):
            row = proof['row']
            require(previous <= row['started_ns'] <= row['ended_ns'] <= manifest['ended_ns'],
                    'measurement outside signed interval')
            previous = row['ended_ns']
            result = observation(row, meta, case, plan['engines'][name],
                                 proof['measure'], proof['warmup'])
            require(not saved['error'] and all(
                str(result[k]) == saved[k] for k in
                ('arm', 'case', 'round', 'position', 'count', 'sha256', 'config')),
                'unexpected observation')
            for key in ('ops_s', 'p50_us', 'p99_us', 'p999_us', 'cpu_us', 'Pss'):
                require(result[key] == float(saved[key]), 'metric mismatch: '+key)
            if meta['arm'] in ('AA', 'AA2'):
                continue
            result['server_pct'] = 100*row['cpu_ns']/1e9/row['wall']/case['cores']
            groups.setdefault((name, case['name']), []).append(result)
    summary = []
    for name, engine in plan['engines'].items():
        for case in plan['cases']:
            rows = groups[name, case['name']]
            require([r['round'] for r in rows] == list(range(1, 13)), 'missing round')
            stats = {k: median(r[k] for r in rows) for k in
                     ('ops_s', 'p50_us', 'p99_us', 'p999_us', 'cpu_us', 'Pss', 'server_pct')}
            q = quantiles([r['ops_s'] for r in rows], method='inclusive')
            summary.append(dict(db=name, version=BUILDS.get(name, engine['version']),
                                case=case['name'], cores=case['cores'], **stats,
                                iqr_pct=100*(q[2]-q[0])/q[1],
                                client_avg=median(r['client_pct'] for r in rows),
                                busy=max(r['busiest_pct'] for r in rows)))
    return plan, checked, summary


def build(src, dst):
    rows, evidence, baseline = [], [], None
    for batch in BATCHES:
        folder = src/batch
        require(not folder.is_symlink() and not any(f.is_symlink() for f in folder.rglob('*')),
                'symlink in evidence')
        target = dst/batch
        (target/'report').mkdir(parents=True)
        for f in [*publication.PROOFS, *('report/'+n for n in FILES)]:
            shutil.copyfile(folder/f, target/f)
        plan, checked, summary = verify(target)
        settings = [plan[k] for k in ('cases','client_sha256','server_cpus','client_cpus',
                                      'seed','warmup','settle','rounds')]
        if baseline is None:
            baseline = settings
        require(settings == baseline, 'different workload settings')
        rows.extend(summary)
        evidence.append((batch, checked, escape(' / '.join('nazo-state' if n == 'nazo' else n for n in sorted(plan['engines'])))))
    require(len(rows) == 152 and len({r['db'] for r in rows}) == 8, 'incomplete services')
    if (src/'increments').exists():
        import increments
        rows = increments.replay(src,dst)
    with (dst/'eight48.csv').open('w', newline='', encoding='utf8') as stream:
        writer = csv.DictWriter(stream, fieldnames=list(dict.fromkeys(k for row in rows for k in row)))
        writer.writeheader()
        writer.writerows(rows)
    (dst/'summary.json').write_bytes(json.dumps(rows, separators=(',', ':'), allow_nan=False).encode())
    shutil.copyfile(Path(__file__).with_name('measurements.js'), dst/'chart.js')
    (dst/'index.html').write_text(
        '<!doctype html><meta charset="utf-8"><title>RESP</title>'
        '<meta http-equiv="refresh" content="0;url=../#results">'
        '<a href="../#results">测试结果 · Results</a>', encoding='utf8')
    return evidence
