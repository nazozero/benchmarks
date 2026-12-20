#!/usr/bin/env python3
"""Offline count/HDR/CPU/identity audit. Valid data is not a release verdict."""
import argparse
import csv
import hashlib
import json
import math
from pathlib import Path
import statistics
import sys


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def finite(value):
    if isinstance(value,float) and not math.isfinite(value):
        raise ValueError('non-finite JSON number')
    if isinstance(value,dict):
        for item in value.values():finite(item)
    elif isinstance(value,list):
        for item in value:finite(item)


def histogram(summary,buckets,expected=None):
    if summary is None:
        if expected not in (None,0):raise ValueError('missing active histogram')
        return
    n=summary['samples']
    if type(n) is not int or n<0 or (expected is not None and n!=expected):
        raise ValueError('histogram population mismatch')
    previous=-1;total=0
    for upper,count in buckets:
        if type(upper) is not int or type(count) is not int or upper<=previous or count<=0:
            raise ValueError('invalid recorded HDR bucket')
        total+=count;previous=upper
    if total!=n:raise ValueError('HDR counts do not sum to population')
    def quantile(q):
        if n==0:return None
        rank=math.ceil(q*n);running=0
        for upper,count in buckets:
            running+=count
            if running>=rank:return upper
        raise ValueError('unreachable quantile')
    for name,q in [('p50_ns',.5),('p95_ns',.95),('p99_ns',.99)]:
        if summary[name]!=quantile(q):raise ValueError(f'{name} differs from HDR')
    if summary['p999_ns']!=(quantile(.999) if n>=100000 else None):
        raise ValueError('P99.9 population gate or value violated')
    for raw in ('p999_raw_ns','p999_observed_ns'):
        if raw in summary and summary[raw]!=quantile(.999):raise ValueError('raw P99.9 differs from HDR')


def combine(buckets):
    result={}
    for group in buckets:
        for upper,count in group:result[upper]=result.get(upper,0)+count
    return [[upper,count] for upper,count in sorted(result.items())]


def close(actual,expected):
    if not math.isclose(actual,expected,rel_tol=1e-9,abs_tol=1e-6):
        raise ValueError(f'numeric inconsistency: {actual} != {expected}')


def check_output(row,data,cpu_count):
    errors=[];blocks=[];metrics={}
    try:
        finite(data)
        if row['pass_name']=='observer':
            if len(data)!=8:raise ValueError('observer requires exactly eight phases')
            seen=set()
            for phase in data:
                key=(phase['engine'],phase['mode'])
                if key in seen:raise ValueError('duplicate observer phase')
                seen.add(key)
                if phase['block']!=row['rep'] or phase['ops']!=16_777_216:raise ValueError('observer identity/count mismatch')
                expected={'none':0,'clock':0,'sampled':1_048_576,'full':16_777_216}[phase['mode']]
                if phase['samples']!=expected:raise ValueError('observer sample count mismatch')
                histogram(phase,phase['recorded_buckets'],expected)
                if phase['process_ns']<0 or phase['wall_ns']<=0 or phase['process_ns']>phase['wall_ns']*cpu_count*1.02:
                    raise ValueError('observer CPU window inconsistent')
                for q in ('p95_ns','p99_ns','p999_ns'):
                    if expected==0 and phase[q] is not None:raise ValueError('untimed observer has tails')
            if seen!={(e,m) for e in ['nazo','kevy'] for m in ['none','clock','sampled','full']}:
                raise ValueError('observer phase coverage mismatch')
            blocks.append('observer diagnostic: no transferable clock constant or deployment rank')
            if row['suite']=='observer-smoke':blocks.append('functional observer smoke only')
            return dict(errors=errors,blockers=blocks,metrics=metrics)
        if len(data)!=1:raise ValueError('expected exactly one result object')
        out=data[0];c=out['config']
        if c['engine']!=row['engine'] or c['shards']!=row['shards'] or c['keys']!=row['keys'] or c['seed']!=row['seed']:
            raise ValueError('configuration differs from frozen plan')
        if row['pass_name']=='open':
            if out['schema']!='acceptance-scheduled-response-v1':raise ValueError('unknown scheduled-response schema')
            if c['work']!=row['work'] or c['workers']!=row['workers'] or c['rate']!=row['rate'] or c['value_bytes']!=row['payload']:
                raise ValueError('open workload identity mismatch')
            if c['duration_ms']!=round(row['seconds']*1000) or c['warmup_ms']!=round(row['warmup']*1000):raise ValueError('duration mismatch')
            if any(c[k]!=0 for k in ['spin_ns','checkpoint_ms','maintenance_ms','hot_percent','trace_cpu']):raise ValueError('unplanned open intervention')
            expected=math.ceil((c['warmup_ms']+c['duration_ms'])*c['rate']/1000)-math.ceil(c['warmup_ms']*c['rate']/1000)
            m=out['metrics']
            if not out['semantic_checks_pass'] or any(out[k] for k in ['warmup_errors','final_payload_errors']):raise ValueError('open oracle failure')
            if not (expected==out['expected_offered']==out['api_calls']==m['offered']==m['completed']==m['reads']+m['writes']) or m['errors']:
                raise ValueError('offered/completed/role count mismatch')
            if len(out['workers'])!=row['workers'] or {w['worker'] for w in out['workers']}!=set(range(row['workers'])):
                raise ValueError('open worker identity coverage mismatch')
            windows=math.ceil(c['duration_ms']/1000)
            if len(out['windows'])!=windows or {w['scheduled_window'] for w in out['windows']}!=set(range(windows)):
                raise ValueError('open window identity coverage mismatch')
            if sum(w['metrics']['offered'] for w in out['windows'])!=expected:raise ValueError('window count mismatch')
            def audit_measurements(v):
                n=v['offered']
                if n!=v['reads']+v['writes']:raise ValueError('role counts mismatch')
                for boundary in ['arrival_to_finish','arrival_to_start','start_to_finish']:
                    h=v[boundary];histogram(h,h['recorded_buckets'] if h else [],n)
                    for role,count in [('read',v['reads']),('write',v['writes'])]:
                        h=v[role+'_latency'][boundary];histogram(h,h['recorded_buckets'] if h else [],count)
                for boundary in ['arrival_to_finish','arrival_to_start','start_to_finish']:
                    aggregate=(v[boundary] or {}).get('recorded_buckets',[])
                    roles=[(v[r+'_latency'][boundary] or {}).get('recorded_buckets',[]) for r in ['read','write']]
                    if combine(roles)!=aggregate:raise ValueError('open role HDR union mismatch')
            audit_measurements(m)
            for window in out['windows']:audit_measurements(window['metrics'])
            for worker in out['workers']:audit_measurements(worker['metrics'])
            for group in [out['windows'],out['workers']]:
                for boundary in ['arrival_to_finish','arrival_to_start','start_to_finish']:
                    if combine([(x['metrics'][boundary] or {}).get('recorded_buckets',[]) for x in group])!=m[boundary]['recorded_buckets']:
                        raise ValueError('worker/window HDR union mismatch')
            external=row['engine'] in ['redis','valkey']
            for key in ['memory_before','memory_after']+(['server_memory_before','server_memory_after'] if external else []):
                if out[key] is None or any(out[key].get(f) is None for f in ['rss_kib','pss_kib']):
                    raise ValueError('open RSS/PSS unavailable')
            if external and (out['server_cpu_ns'] is None or out['server_cpu_ns']<0):
                raise ValueError('open server CPU unavailable')
            if out['total_cpu_ns_per_completed'] is None:raise ValueError('open total CPU unavailable')
            close(out['total_cpu_ns_per_completed'],(out['process']['cpu_ns']+(out['server_cpu_ns'] or 0))/expected)
            qualified=(out['warmup_backlog_ns']==0 and out['cpu_snapshot_late_ns']<=1_000_000)
            if out['cpu_accounting_qualified']!=qualified:raise ValueError('open CPU qualification mismatch')
            if not qualified:blocks.append('process CPU scope unqualified: warmup backlog or late snapshot')
            h=m['arrival_to_finish']
            for role in ('read','write'):
                roleh=m[role+'_latency']['arrival_to_finish']
                if roleh and roleh['samples']<100000:blocks.append(f'{role} P99.9 sample gate not met')
            metrics={'operations':expected,'throughput':out['completed_ops_per_second_including_background_drain'],
                     'cpu_ns_per_op':out['total_cpu_ns_per_completed'] if qualified else None,
                     'deadline_fraction':m['completed_within_measurement_deadline']/expected,
                     'drain_ns':out['all_work_drain_ns'],'p95_ns':h['p95_ns'],'p99_ns':h['p99_ns'],'p999_ns':h['p999_ns'],
                     'read_p99_ns':(m['read_latency']['arrival_to_finish'] or {}).get('p99_ns'),
                     'write_p99_ns':(m['write_latency']['arrival_to_finish'] or {}).get('p99_ns'),
                     'read_p999_ns':(m['read_latency']['arrival_to_finish'] or {}).get('p999_ns'),
                     'write_p999_ns':(m['write_latency']['arrival_to_finish'] or {}).get('p999_ns')}
            blocks.append('scheduled response: no actual producer enqueue or pure-engine CPU measured')
        else:
            if out['harness']!='acceptance-closed-v1':raise ValueError('unknown closed-loop schema')
            for config,field in [('workload','work'),('mode','durability'),('pass','pass_name'),('threads','workers'),
                                 ('payload','payload'),('pipeline','pipeline'),('io_threads','io_threads')]:
                if c[config]!=row[field]:raise ValueError(f'closed configuration mismatch: {config}')
            if row['suite'] == 'compact':
                if c['sample_every'] != 16:
                    raise ValueError('compact dataset or sampling mismatch')
                if out['result']['oracle']['verified_keys'] != row['keys']:
                    raise ValueError('incomplete compact oracle')
            for key in ['seconds','warmup']:close(c[key],row[key])
            if not out['result']['oracle'].get('passed'):raise ValueError('full-payload/final-state oracle failed')
            if row['durability']=='durable' and not out['result'].get('clean_reopen_oracle',{}).get('passed'):
                raise ValueError('clean reopen oracle missing or failed')
            m=out['result']['measurement'];n=m['operations']
            if n<=0 or m['errors'] or sum(m[x] for x in ['read_operations','write_operations','churn_pairs','transactions'])!=n:
                raise ValueError('closed operation count mismatch')
            if len(m['workers'])!=row['workers'] or {w['worker_id'] for w in m['workers']}!=set(range(row['workers'])):
                raise ValueError('closed worker identity coverage mismatch')
            for worker in m['workers']:
                if sum(worker[x] for x in ['read_operations','write_operations','churn_pairs','transactions'])!=worker['operations']:
                    raise ValueError('worker role count mismatch')
            if sum(w['operations'] for w in m['workers'])!=n:raise ValueError('worker operation count mismatch')
            if sum(w['worker_cpu_ns'] for w in m['workers'])!=m['worker_cpu_ns']:raise ValueError('worker CPU sum mismatch')
            close(m['operations_per_second'],n/m['elapsed_seconds'])
            if m['process_cpu_after_ns']-m['process_cpu_before_ns']!=m['client_cpu_ns']:raise ValueError('process CPU endpoints disagree')
            if m['client_cpu_ns']>m['process_cpu_wall_window_ns']*cpu_count*1.02:raise ValueError('impossible CPU/window ratio')
            if m['worker_cpu_ns']>m['client_cpu_ns']*1.02:raise ValueError('worker CPU exceeds enclosing process CPU')
            close(m['total_cpu_ns_per_operation'],(m['client_cpu_ns']+(m['server_cpu_ns'] or 0))/n)
            phase=row['pass_name'];samples=m['latency']['samples']
            expected_samples=0 if phase in ['throughput','verify'] else n//row['pipeline'] if phase=='latency' else None
            if phase=='sampled':
                # One random sample per complete block per worker. A final partial
                # block may contain zero or one; do not borrow another role's count.
                low=sum(w['operations']//row['pipeline']//16 for w in m['workers'])
                high=low+sum(bool((w['operations']//row['pipeline'])%16) for w in m['workers'])
                if not low<=samples<=high:raise ValueError('sampled population outside stratified bounds')
            histogram(m['latency'],m['latency_hdr']['recorded_buckets'],expected_samples)
            for role in ('read','write'):
                h=m[role+'_latency'];histogram(h,m[role+'_latency_hdr']['recorded_buckets'])
                if h['samples'] and h['samples']<100000:blocks.append(f'{role} P99.9 sample gate not met')
            if samples!=m['read_latency']['samples']+m['write_latency']['samples']:raise ValueError('role sample counts disagree')
            if combine([m['read_latency_hdr']['recorded_buckets'],m['write_latency_hdr']['recorded_buckets']])!=m['latency_hdr']['recorded_buckets']:
                raise ValueError('closed role HDR union mismatch')
            role_calls={'read':m['read_operations']//row['pipeline'],
                        'write':m['write_operations']//row['pipeline']+m['churn_pairs']+m['transactions']}
            for role,count in role_calls.items():
                nsamples=m[role+'_latency']['samples']
                if nsamples>count or (phase=='latency' and nsamples!=count):
                    raise ValueError('closed role samples disagree with operation roles')
            if sum(w['latency']['samples'] for w in m['workers'])!=samples:raise ValueError('worker sample counts disagree')
            for key in ['client_before','client_after']+(['server_before','server_after'] if row['engine'] in ['redis','valkey'] else []):
                if any(m[key].get(f) is None for f in ['rss_kib','pss_kib']):raise ValueError('missing RSS/PSS')
            if row['engine'] in ['redis','valkey']:
                if m['server_cpu_ns'] is None or m['server_cpu_ns']<0:raise ValueError('missing/negative server CPU')
                config=out['result']['effective_configuration'];version='redis_version:8.12.0' if row['engine']=='redis' else 'valkey_version:9.2.1'
                if version not in config['server_info']:raise ValueError('runtime server version mismatch')
            h=m['latency'];peak=m['total_sampled_peak']
            metrics={'operations':n,'throughput':m['operations_per_second'],'cpu_ns_per_op':m['total_cpu_ns_per_operation'],
                     'rss_kib':peak['rss_kib'],'pss_kib':peak['pss_kib'],'p95_ns':h['p95_ns'],
                     'p99_ns':h['p99_ns'],'p999_ns':h['p999_ns'],
                     'read_p99_ns':m['read_latency']['p99_ns'],'write_p99_ns':m['write_latency']['p99_ns'],
                     'read_p999_ns':m['read_latency']['p999_ns'],'write_p999_ns':m['write_latency']['p999_ns']}
            if row['durability']=='durable':blocks.append('sync-success/clean reopen verified; independent ACK-crash gate required')
        if row['suite']=='smoke':blocks.append('functional smoke: never performance evidence')
    except (KeyError,TypeError,ValueError,ZeroDivisionError,OverflowError) as error:
        errors.append(f'{type(error).__name__}: {error}')
    return {'errors':errors,'blockers':blocks,'metrics':metrics}


def audit(plan_path,runs_root=None):
    plan_path=Path(plan_path).resolve();p=json.loads(plan_path.read_text());digest=sha(plan_path)
    if p.get('schema')!='acceptance-plan-v1' or not isinstance(p.get('rows'),list) or not p['rows']:
        raise ValueError('expected a nonempty acceptance-plan-v1 campaign')
    if p.get('suite') == 'compact':
        if __package__:
            from .accept import rows_for
        else:
            from accept import rows_for
        reps = p['repetitions']
        expected = rows_for('compact', reps)
        if reps < 5 or len(expected) != len(p['rows']) or any(
                any(actual.get(k) != v for k, v in spec.items())
                for actual, spec in zip(p['rows'], expected)):
            raise ValueError('incomplete or changed compact campaign')
    ids=[r.get('id') for r in p['rows']]
    if any(not isinstance(v,str) or not v for v in ids) or len(set(ids))!=len(ids):
        raise ValueError('campaign row IDs must be nonempty and unique')
    reports=[];errors=[];blocks=[]
    for row in p['rows']:
        directory=Path(runs_root)/row['id'] if runs_root is not None else Path(row['directory'])
        path=directory/'receipt.json'
        if not path.exists():errors.append(f'{row["id"]}: missing receipt');continue
        r=json.loads(path.read_text())
        if r['status']!='recorded' or r['plan_sha256']!=digest or r['row']!=row:
            errors.append(f'{row["id"]}: failed or wrong frozen identity');continue
        try:
            for name,expected in r['artifacts'].items():
                if sha(directory/name)!=expected:raise ValueError('artifact mismatch: '+name)
            data=[json.loads(line) for line in (directory/'stdout.jsonl').read_text().splitlines() if line.strip()]
            v=check_output(row,data,len(p['cpus']))
            errors.extend(row['id']+': '+e for e in v['errors'])
            blocks.extend(row['id']+': '+e for e in v['blockers'])
            reports.append(dict(row,**v['metrics'],validation=v))
        except (OSError,ValueError,KeyError) as e:errors.append(f'{row["id"]}: {e}')
    pairs=[]
    fields=['suite','rep','work','workers','pass_name','keys','payload','shards','pipeline','io_threads','durability','seconds','warmup','rate','seed']
    groups={}
    for r in reports:groups.setdefault(tuple(r[k] for k in fields),{})[r['engine']]=r
    for key,group in groups.items():
        if 'nazo' not in group:continue
        for ref in ['kevy','redis','valkey']:
            if ref not in group:continue
            a,b=group['nazo'],group[ref];rec={k:a[k] for k in fields};rec.update(reference=ref)
            for metric in ['throughput','cpu_ns_per_op','rss_kib','pss_kib','p95_ns','p99_ns','p999_ns',
                           'read_p99_ns','write_p99_ns','read_p999_ns','write_p999_ns','deadline_fraction','drain_ns']:
                av,bv=a.get(metric),b.get(metric)
                rec[metric+'_ratio']=av/bv if av is not None and bv not in (None,0) else None
            pairs.append(rec)
    summary=[];grouped={}
    for r in pairs:
        key=tuple((k,v) for k,v in r.items() if k not in ['rep','seed'] and not k.endswith('_ratio'))
        grouped.setdefault(key,[]).append(r)
    for key,rows in grouped.items():
        v=dict(key);v['paired_runs']=len(rows)
        for metric in [k for k in rows[0] if k.endswith('_ratio')]:
            values=[r[metric] for r in rows if r[metric] is not None]
            v[metric]={'median':statistics.median(values),'min':min(values),'max':max(values),'n':len(values)} if values else None
        summary.append(v)
    return {'schema':'acceptance-audit-v1','plan_sha256':digest,'expected_jobs':len(p['rows']),
            'recorded_jobs':len(reports),'data_valid':not errors,'errors':errors,'row_qualification_notes':blocks,
            'performance_approval':'NOT ISSUED: inspect all roles/repetitions, hardware and crash gates, then independent V review',
            'external_gates':p['policy']['required_external_gates'],'smoke_only':p['smoke_only'],
            'rows':reports,'paired_ratios':pairs,'paired_summary':summary}


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--plan',required=True,type=Path)
    p.add_argument('--output',type=Path,required=True)
    p.add_argument('--runs-root',type=Path,help='relocated raw runs directory; frozen plan/receipt bytes remain unchanged')
    args=p.parse_args()
    result=audit(args.plan,args.runs_root)
    with args.output.open('x') as out:json.dump(result,out,indent=2,allow_nan=False);out.write('\n')
    print(json.dumps({k:result[k] for k in ['expected_jobs','recorded_jobs','data_valid','smoke_only','performance_approval']}))
    return 0 if result['data_valid'] else 1


if __name__=='__main__':sys.exit(main())
