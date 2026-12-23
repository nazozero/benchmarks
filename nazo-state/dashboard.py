"""Deterministic, offline bilingual analysis. All display data come from the frozen plan and receipts."""
from statistics import median
import pareto
import hashlib

from suite import ROOT, canonical


def build(plan, summary, decisions, intervals, results, output, checksum, demo=False, machine=None, quality=None):
    names = sorted(plan['engines'])
    by_case = {c['name']:c for c in plan['cases']}
    base = {(r['case'].split('-',1)[1],r['arm']):r['ops_s'] for r in summary
            if by_case[r['case']]['cores']==1}
    data = []
    for r in summary:
        if r['arm'] not in names:
            continue
        c = by_case[r['case']]
        n = c['cores']
        ref = base.get((r['case'].split('-',1)[1],r['arm']))
        data.append(dict(r, cores=n, per_core=r['ops_s']/n,
                         per_gib=r['ops_s']*1024/r['Pss'] if r['Pss'] else None,
                         speedup=r['ops_s']/ref if ref else None,
                         efficiency=r['ops_s']/ref/n*100 if ref else None))
    evidence = []
    for name in names:
        e = plan['engines'][name]
        rows = [r for r in results if r['arm']==name]
        evidence.append(dict(name=name, sha=e['sha256'], version=e['version'] if e.get('origin') else None,
            config=sorted({r.get('config','unknown') for r in rows}),
            busy=max((r['busiest_pct'] for r in rows if r.get('busiest_pct') is not None),default=None),
            scale=median([r['client_scale'] for r in rows if r.get('client_scale') is not None] or [0])))
    points,coverage = pareto.analyze(plan,results,decisions)
    groups,aggregate = pareto.composite(plan,results,points)
    chunks = {}
    def chunk(name, values, code=''):
        body = code.encode()+b'\nreportChunks.set('+canonical(name)+b','+canonical(values)+b');\n'
        file = name+'-'+hashlib.sha256(body).hexdigest()[:16]+'.js'
        (output/file).write_bytes(body)
        chunks[name] = file

    methods = (ROOT/'methods.js').read_text(encoding='utf-8')
    chunk('methods',dict(specs=plan['cases']),methods.split('function machineView')[0])
    chunk('hardware',dict(machine=machine or {}),'function machineView'+methods.split('function machineView')[1])
    chunk('evidence',dict(evidence=evidence, pilot={'capabilities':plan.get('pilot',{}).get('capabilities')},
                          clientVerified=bool(plan.get('client_origin'))))
    chunk('performance',dict(rows=data,decisions=decisions))
    for i,case in enumerate(by_case):
        chunk('paired'+str(i),dict(intervals=[r for r in intervals if r['case']==case],
                                  decisions=[r for r in decisions if r['case']==case]))
    for tier in sorted({r['cores'] for r in data}):
        def subset(items):
            return [r for r in items if r['cores']==tier]
        chunk('overview'+str(tier),dict(composite=subset(aggregate),groups=subset(groups),
              frontier=subset(points),coverage=subset(coverage),
              costs=[dict(case=r['case'],arm=r['arm'],Pss=r['Pss']) for r in subset(data)]))
    payload = dict(quality=quality,chunks=chunks,names=names,checksum=checksum,proof=bool(plan.get("signer_sha256")),demo=demo,scope=plan['scope'],
                   reason=plan['scope_reason'],requested=plan.get('requested_scope',plan['scope']),
                   selection=plan.get('selection',{}),tiers=sorted({r['cores'] for r in data}),
                   cases=list(by_case),rounds=plan['rounds'],windows=len(results))
    template = (ROOT/'dashboard.html').read_text(encoding='utf-8')
    template = template.replace('@@FRONTIER@@',(ROOT/'frontier.js').read_text(encoding='utf-8'))
    (output/'index.html').write_text(template.replace('@@DATA@@',canonical(payload).decode().replace('<','\\u003c')),
                                     encoding='utf-8')
    return data,points,coverage,groups,aggregate
