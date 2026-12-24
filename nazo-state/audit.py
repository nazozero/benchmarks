"""Public inputs for deterministic replay. No service paths, logs or process IDs."""
import hashlib
import json
import math
import tempfile
from pathlib import Path

import evidence
import pilot
import two_hour as timed
from measure import require
from suite import canonical, digest


def pick(obj, keys):
    return {k:obj[k] for k in keys.split() if k in obj}


def protocol(plan, checksum):
    p = pick(plan, 'profile contract seed automatic server_cpus client_cpus requested_scope '
                   'client_origin client_sha256 signer_sha256 pilot min_coverage scope '
                   'cases schedule rounds selection budget warmup settle control control2 scope_reason')
    p['engines'] = {name:pick(e,'project sha256 launch_sha256 version origin custom_threads tuning')
                    for name,e in plan['engines'].items()}
    p['private_sha256'] = checksum
    p['rules'] = 2
    p['client_busy_limit_pct'] = evidence.CLIENT_BUSY_LIMIT
    return p


def imprint(plan, checksum):
    return hashlib.sha256(canonical(protocol(plan,checksum))).hexdigest()


def sanitize(row, raw, warm):
    def phase(data):
        if 'histogram' in data:
            return pick(data,'cycles count requests elapsed_ns clients histogram')
        stats = data['ALL STATS']
        t = stats['Totals']
        totals = pick(t,'Count Ops/sec Misses/sec Hits/sec Errors')
        for k in ('Connection Errors','Retry Attempts','Retried Ops','Percentile Latencies'):
            if k in t:
                totals[k] = t[k]
        totals['Time-Serie'] = {k:{'Count':v['Count'],'Bytes RX':v['Bytes RX']}
                                for k,v in t['Time-Serie'].items()}
        runtime = stats['Runtime']
        clean = dict(Totals=totals,Runtime={k:runtime[k] for k in ('Interrupted','Unanswered requests')},
                     CPU=pick(stats['CPU'],'avg_cpu_utilization_pct'))
        for k in ('Gets','Sets'):
            if k in stats:
                clean[k] = pick(stats[k],'Count Hits/sec')
        return {'ALL STATS':clean,'configuration':pick(data.get('configuration',{}),
                                                        'ratio key_pattern expiry_range')}
    receipt = pick(row,'case round position arm verified completed cpu_ns wall samples hz expiry server_threads_selected server_threads_reported '
                       'persistence confirmation config_before config_after runtime_before runtime_after changed_keys bulk started_ns ended_ns')
    ids = {}
    times = row['thread_samples']
    receipt['thread_samples'] = [[stamp-times[0][0],{str(ids.setdefault(tid,len(ids))):v
                                  for tid,v in ticks.items()}] for stamp,ticks in times]
    return dict(row=receipt,measure=phase(raw),warmup=phase(warm))


def check_elapsed(row, case):
    # A server window also includes launch, verification and shutdown.
    # Allow the same 2% timing tolerance as the phase checks.
    elapsed = (row['ended_ns']-row['started_ns'])/1e9
    require(elapsed >= .98*(case['seconds']+1)+.1, 'window shorter than workload')


def origins_known(plan):
    return bool(plan.get('client_origin')) and all(e.get('origin') for e in plan['engines'].values())


def quality(plan, results, decisions):
    reasons = []
    if not origins_known(plan):
        reasons.append('unverified_origin')
    if not plan.get('pilot') or len(plan['engines'])<2:
        reasons.append('missing_comparison')
    if any(r['config']!='matched' for r in results):
        reasons.append('config_unverified')
    if not plan.get('selection',{}).get('headroom'):
        reasons.append('client_or_window')
    if any(r.get(k) is None for r in results for k in ('client_pct','busiest_pct')):
        reasons.append('missing_client_sample')
    if any(r.get(k) is not None and r[k]>evidence.CLIENT_BUSY_LIMIT
           for r in results for k in ('client_pct','busiest_pct')):
        reasons.append('client_busy')
    primary = ('ops_s','p99_us','Pss')
    tiers = []
    for n in sorted({c['cores'] for c in plan['cases']}):
        cases = [c['name'] for c in plan['cases'] if c['cores']==n]
        valid = [d['case'] for d in decisions if d['case'] in cases and all(
            d[m]=='unresolved' or d[m].startswith('observed:') for m in primary)]
        minimum = max(2,math.ceil(len(cases)*plan['min_coverage']/100))
        tiers.append(dict(cores=n,planned=len(cases),eligible=len(valid),minimum=minimum))
        if len(valid)<minimum:
            reasons.append('coverage_cpu'+str(n))
    return dict(reasons=reasons,tiers=tiers)


def export(output,plan,checksum,observations,machine,quality):
    for name,data in [('protocol',protocol(plan,checksum)), ('observations',dict(machine=machine,windows=observations)),
                      ('quality',quality)]:
        (output/(name+'.json')).write_bytes(canonical(data))


def verify(folder, manifest):
    """Reconstruct the schedule, measurements, decisions, CSVs and dashboard offline."""
    from bench import windows,inventory
    from report import observation,render
    require(digest(folder/'protocol.json')==manifest['protocol_sha256'],'public protocol changed')
    plan = json.loads((folder/'protocol.json').read_bytes())
    require(plan['private_sha256']==manifest['plan_sha256'] and plan['rules']==2
            and plan['client_busy_limit_pct']==evidence.CLIENT_BUSY_LIMIT
            and plan['signer_sha256']==manifest['signer_sha256'] and plan['profile']==timed.PROFILE
            and plan['automatic'] is True and plan['min_coverage']==timed.MIN_COVERAGE,
            'wrong protocol binding')
    require(plan['seed']==2026 and plan['requested_scope'] in ('auto','kv','full'), 'unexpected selection')
    server,client = plan['server_cpus'],plan['client_cpus']
    require(server and len(server)<=len(client)<=len(server)+1 and
            len(set(server+client))==len(server+client),'invalid CPU split')
    require(len({e['sha256'] for e in plan['engines'].values()})==len(plan['engines']),
            'duplicate engines')
    timed.check_origins(plan)
    require(all(plan[k]==v for k,v in timed.protocol(plan).items()), 'different frozen schedule or settings')
    pilot.validate_contracts(plan)
    data = json.loads((folder/'observations.json').read_bytes())
    require(data['machine']['server']==server and data['machine']['client']==client,
            'hardware allocation mismatch')
    results = []
    previous = manifest['started_ns']
    require(manifest['ended_ns']-previous <= timed.LIMIT*10**9, 'time budget exceeded')
    for (_,case,arm,meta),proof in zip(windows(plan),data['windows'],strict=True):
        row = proof['row']
        require(previous<=row['started_ns']<=row['ended_ns']<=manifest['ended_ns'],'invalid window order')
        previous = row['ended_ns']
        results.append(observation(row,meta,case,plan['engines'][arm],proof['measure'],proof['warmup']))
    with tempfile.TemporaryDirectory() as tmp:
        output = Path(tmp)/'report'
        render(plan,results,data['windows'],data['machine'],manifest['plan_sha256'],output)
        require(inventory(output)==manifest['reports'],'independent public replay mismatch')
