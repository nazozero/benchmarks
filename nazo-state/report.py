"""Recompute the scorecard from receipts. Never discard an inconvenient round."""
import csv
import dashboard
import audit
import evidence
import paired
import tuning
import two_hour as timed
import json
import math
from statistics import median

from measure import metrics, require, response_bytes, writes
from suite import COMPACT_SETTLE, COMPACT_WARMUP, digest, order, suite

METRICS = ('ops_s', 'cpu_us', 'p99_us', 'p999_us', 'Pss', 'Pss_Anon', 'Pss_File')


def decide(values, control, metric):
    """Symmetric rule. Small or inconsistent effects are unresolved."""
    base, repeat = values[control], values['AA']
    noise = median(abs(math.log(a/b)) for a, b in zip(base, repeat, strict=True))
    if noise > math.log(1.05):
        return 'noisy'
    sign = 1 if metric == 'ops_s' else -1
    for name, times in values.items():
        if name == 'AA':
            continue
        for other, ref in values.items():
            if other in (name, 'AA'):
                continue
            gains = [sign*math.log(a/b) for a, b in zip(times, ref, strict=True)]
            if median(gains) <= math.log(1.05) or sum(g > 0 for g in gains)*6 < len(gains)*5:
                break
        else:
            return name
    return 'unresolved'


def table(path, rows):
    fields = list(dict.fromkeys(k for row in rows for k in row))
    with path.open('x', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def extract(folder, meta, case, engine):
    row = json.loads((folder/'receipt.json').read_bytes())
    require(all(row[k] == v for k, v in meta.items()), 'order mismatch')
    if 'failure' in row:
        return {**meta, 'error': row['failure'].strip().splitlines()[-1]}
    require(row['verified'] == case['keys'], 'missing verification')
    raw = json.loads((folder/'measure.json').read_bytes())
    warm = None
    if 'cores' in case:
        warm = json.loads((folder/'warmup.json').read_bytes())
        for phase in ('measure','warmup'):
            expected = case['args'].copy()
            if phase == 'warmup':
                expected[expected.index('--test-time')+1] = '1'
            actual = json.loads((folder/(phase+'.argv')).read_bytes())
            require(actual[-len(expected):] == expected, 'client parameters changed')
    result = observation(row, meta, case, engine, raw, warm)
    if warm is not None:
        result['_audit'] = audit.sanitize(row,raw,warm)
    return result


def observation(row, meta, case, engine, raw, warm, *, warmup_limit=None):
    require(all(row[k] == v for k,v in meta.items()), 'order mismatch')
    require(row['verified']==case['keys'], 'missing verification')
    custom = case.get('family') in ('extended','dataset')
    if case.get('family')=='dataset':
        import datasets
        if 'bulk' in case:
            for phase in ('preload','verify'):
                datasets.check_transfer(case,phase,row['bulk'][phase])
            require(row['bulk']['verify']['changed']==row['changed_keys'],'wrong overwrite record')
            bulk_ns=sum(row['bulk'][phase]['elapsed_ns'] for phase in ('preload','verify'))
            require(row['ended_ns']-row['started_ns']>=bulk_ns+raw['elapsed_ns']+warm['elapsed_ns'],
                    'bulk phases overlap measured work')
        datasets.verify_changes(case,row['completed'],row['changed_keys'])
    if custom:
        import extended
        result = extended.stats(raw,case,case['seconds'])
    else:
        result = metrics(raw, case)
    if 'cores' in case:
        audit.check_elapsed(row,case)
        if custom:
            warm_result = extended.stats(warm,case,1,warmup_limit=warmup_limit)
        else:
            warm_result = metrics(warm, case)
            response_bytes(warm, case)
        for phase,duration in ((warm_result,1),(result,case['seconds'])):
            require(duration*.98 <= phase['elapsed'] <= ((warmup_limit if phase is warm_result else None) or duration*1.1+.05), 'wrong duration')
        start,end = row['runtime_before'],row['runtime_after']
        result.update(config=evidence.equivalence(row['config_before'],row['config_after'],start,end),
                      busiest_pct=evidence.busiest(row['thread_samples'], row['hz']),
                      server_threads=start['threads'],server_threads_after=end['threads'])
        if case['family']=='kv':
            result.update(gets=raw['ALL STATS']['Gets']['Count'],sets=raw['ALL STATS']['Sets']['Count'])
            if writes(case):
                require(0 < row.get('changed_keys',0) <= min(case['keys'],result['sets']),
                        'missing measured overwrite evidence')
                result['changed_keys'] = row['changed_keys']
        for when in ('config_before','config_after'):
            result.update({when+'_'+k:v for k,v in row[when].items()})
    if 'ttl' in case:
        exp = row['expiry']
        require(0 < exp['live'] <= case['keys'] and
                0 <= exp['min_pttl_ms'] < exp['max_pttl_ms'] <= case['ttl'][1]*1000,
                'invalid expiry evidence')
        if not case['expiring']:
            require(exp['live']==case['keys'], 'missing TTL keys')
        result.update(row['expiry'], misses_s=raw['ALL STATS']['Totals']['Misses/sec'],
                      hits_s=raw['ALL STATS']['Totals']['Hits/sec'])
    if not custom:
        response_bytes(raw, case)
    require(row['completed'] == result['count'], 'wrong completed count')
    require(row['cpu_ns'] > 0 and result['elapsed'] > 0, 'missing CPU or request duration')
    if 'cores' in case:
        selected=tuning.setting(engine,case['cores'])
        require(row.get('server_threads_selected')==selected,'wrong server thread setting')
        require(row.get('server_threads_reported') in (None,selected),'reported thread mismatch')
        # The launcher can spend an extra second waiting after the last request.
        # Process CPU includes a small amount of setup/teardown, so these are estimates.
        cores_used=row['cpu_ns']/1e9/result['elapsed']
        result.update(cpu_cores=cores_used,server_pct=100*cores_used/case['cores'],
                      server_threads_selected=selected)
    samples = [m for t, m in row['samples'] if .1*case['seconds'] <= t <= .95*case['seconds']]
    require(len(samples) >= 2, 'insufficient PSS samples')
    mem = {k: median(m[k] for m in samples)/1024 for k in samples[0]}
    return dict(meta, **result, **mem, peak_sampled_mib=max(m['Pss'] for m in samples)/1024,
                cpu_us=row['cpu_ns']/result['count']/1000, client_pct=None if custom else raw['ALL STATS']['CPU']['avg_cpu_utilization_pct'],
                wall=row['wall'], sha256=engine['sha256'], error='')


def score(rows, plan, case, metric):
    if any(r['error'] for r in rows):
        return 'failed'
    if case.get('expiring') and case['ratio'] != '1:0':
        return 'unpaired'  # hit ratios vary with server throughput
    if plan['profile'] == 'smoke':
        return 'smoke'
    if any(not evidence.client_within_limit(r['client_pct']) or r['wall'] <= 0 or
           not .98*case['seconds'] <= r['elapsed'] <= case['seconds']*1.06 for r in rows):
        return 'client_or_window'
    # Even if pipeline responses are correlated, require enough whole batches.
    minimum = {'p999_us': 100000, 'p99_us': 10000}.get(metric, 1)
    if any(r['count'] < minimum*case['pipeline'] or r[metric] <= 0 for r in rows):
        return 'insufficient'
    values = {name: [r[metric] for r in rows if r['arm'] == name]
              for name in timed.arms(plan)}
    if plan['profile'] == timed.PROFILE:
        if any(not evidence.client_within_limit(r.get('busiest_pct')) for r in rows):
            return 'client_or_window'
        if case['threads'] > 1 and any(
                median(r['client_scale'] for r in rows if r['arm'] == arm) > 1.10
                for arm in timed.arms(plan)):
            return 'client_scaling'
        if any(r.get('config') != 'matched' for r in rows):
            return 'config_unverified'
        if plan.get('pilot') and not audit.origins_known(plan):
            return 'source_unverified'
        for label, key in [('AA','control'), ('AA2','control2')]:
            if label in values:
                pairs = zip(values[plan[key]], values[label], strict=True)
                if median(abs(math.log(a/b)) for a,b in pairs) > math.log(1.05):
                    return 'noisy'
        if plan.get('selection') and not plan['selection']['headroom']:
            return 'client_or_window'
        if not plan.get('selection') or case['threads'] == 1 or len(plan['engines']) == 1:
            return 'unpaired'
        candidate = paired.winner(rows, plan['engines'], metric)
        return 'observed:'+candidate if candidate != 'unresolved' else candidate
    return decide(values, plan['control'], metric)


def report(root, checksum, output):
    from bench import inventory, source, windows
    plan = json.loads((root/'plan.json').read_bytes())
    require(digest(root/'plan.json') == checksum, 'not the preregistered plan')
    require(plan['source'] == source(), 'use original tool revision')
    require(json.loads((root/'SHA256.json').read_bytes()) == inventory(root), 'edited receipts')
    if plan['profile'] == timed.PROFILE:
        timed.validate(plan)
    else:
        require(plan['cases'] == suite(plan['profile']), 'workload changed')
    if plan['profile'] == 'compact':
        require(plan['contract'] == 'memory' and plan['warmup'] == COMPACT_WARMUP
                and plan['settle'] == COMPACT_SETTLE, 'compact protocol changed')
    if plan['profile'] != 'smoke':
        require(plan['review']['engines'] == plan['engines'] and
                plan['review']['contract'] == plan['contract'], 'review mismatch')
    results, observations = [], []
    for ident, case, arm, meta in windows(plan):
        r = extract(root/ident, meta, case, plan['engines'][arm])
        if '_audit' in r:
            observations.append(r.pop('_audit'))
        results.append(r)
    machine = None
    if plan['profile']==timed.PROFILE:
        machine = dict(plan['hardware'],**{k:json.loads((root/(k+'.json')).read_bytes()) for k in ('before','after')})
    render(plan,results,observations,machine,checksum,output,verbose=True)


def render(plan,results,observations,machine,checksum,output,*,verbose=False):
    groups = {case['name']: [] for case in plan['cases']}
    summary, decisions, intervals = [], [], []
    for r in results:
        if plan.get('selection'):
            engine = {'AA':plan['control'],'AA2':plan.get('control2')}.get(r['arm'],r['arm'])
            scaling = plan['pilot']['scaling'].get(engine,{})
            r['client_scale'] = max((s['scale'] for s in scaling.values()),default=1)
        groups[r['case']].append(r)
    for case in plan['cases']:
        name = case['name']
        rows = groups[name]
        scheduled = order(timed.arms(plan), plan['rounds'], [plan['seed'], name])
        require(plan['schedule'][name] == (scheduled[:1] if plan['profile'] == 'smoke' else scheduled),
                'incomplete schedule')
        decisions.append(dict(case=name, **{k: score(rows, plan, case, k) for k in METRICS}))
        if plan['profile'] == timed.PROFILE and not any(r['error'] for r in rows):
            for metric in METRICS:
                intervals.extend(dict(case=name, decision=decisions[-1][metric], **effect)
                                 for effect in paired.effects(rows, plan['engines'], metric))
        for arm in timed.arms(plan):
            subset = [r for r in rows if r['arm'] == arm]
            if any(r['error'] for r in subset):
                continue
            item=dict(case=name,arm=arm,**{k:median(r[k] for r in subset) for k in METRICS})
            if 'cpu_cores' in subset[0]:
                item.update({k:median(x[k] for x in subset) for k in ('cpu_cores','server_pct')})
                item['server_threads_selected']=subset[0]['server_threads_selected']
            summary.append(item)
    if plan['profile'] == timed.PROFILE:
        require(not any(row['error'] for row in results), 'incomplete campaign: no publication')
    output.mkdir(parents=True, exist_ok=False)
    table(output/'pairs.csv', results)
    table(output/'summary.csv', summary)
    table(output/'decisions.csv', decisions)
    if plan['profile'] == timed.PROFILE:
        quality = audit.quality(plan,results,decisions)
        audit.export(output,plan,checksum,observations,machine,quality)
        derived,points,coverage,groups,aggregate = dashboard.build(plan,summary,decisions,intervals,results,output,checksum,machine=machine,quality=quality)
        table(output/'composite-cases.csv',[dict(cores=g['cores'],axis=g['axis'],mode=g['mode'],
              case=c,reason=g['excluded'].get(c,'included')) for g in groups
              for c in [*g['included'],*g['excluded']]])
        if aggregate:
            table(output/'composite.csv',aggregate)
        table(output/'pareto.csv',points)
        table(output/'coverage.csv',coverage)
        table(output/'efficiency.csv',derived)
        table(output/'origins.csv', [dict(engine=name, version=e['version'], sha256=e['sha256'],
              **{k:e.get('origin', {}).get(k, '') for k in ('kind','url','artifact','revision','commands')})
              for name,e in plan['engines'].items()])
    if intervals:
        table(output/'intervals.csv', intervals)
    if verbose:
        for metric in METRICS:
            print(metric, 'planned', len(plan['cases']),
                  {v: sum(d[metric] == v for d in decisions) for v in sorted({d[metric] for d in decisions})})
    require(not any(row['error'] for row in results), 'incomplete campaign: no publication')
