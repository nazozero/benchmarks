"""Paired two-objective frontiers, separated by CPU tier and workload."""
from math import comb, isfinite
from statistics import median, geometric_mean

from measure import require

AXES = ('p99_us', 'Pss', 'cpu_us', 'p999_us')


def dominates(a, b):
    return a[0] >= b[0] and a[1] <= b[1] and a != b


def probability(wins, n):
    return sum(comb(n, k) for k in range(wins, n+1))/2**n


def bounds(values):
    n = len(values)
    i, tail = 0, 0
    while 40*(tail+comb(n, i)) <= 2**n:
        tail += comb(n, i)
        i += 1
    return sorted(values)[i-1], sorted(values)[-i]


def analyze(plan, results, decisions):
    names = sorted(plan['engines'])
    rounds = range(1, plan['rounds']+1)
    require(len(rounds) >= 10, 'insufficient rounds for frontiers')
    index = {}
    for r in results:
        if r['arm'] in names:
            key = (r['case'], r['arm'], r['round'])
            require(key not in index, 'duplicate paired observation')
            index[key] = r
    require(set(index) == {(c['name'],a,k) for c in plan['cases'] for a in names for k in rounds},
            'incomplete or unexpected frontier observations')
    flags = {d['case']: d for d in decisions}
    points, coverage = [], []
    for case in plan['cases']:
        label = case['name']
        for axis in AXES:
            gates = [flags[label][m] for m in ('ops_s',axis)]
            # A paired test can be unavailable even when the measured medians are valid.
            blocked = 'failed' if 'failed' in gates else ''
            if len(names)<2:
                blocked = 'single_service'
            pairs = {a:[(index[label,a,k]['ops_s'], index[label,a,k][axis]) for k in rounds] for a in names}
            require(all(isfinite(x) and isfinite(y) and x>0 and y>=0
                        for series in pairs.values() for x,y in series), 'invalid frontier metrics')
            centers = {a:tuple(map(median,zip(*p))) for a,p in pairs.items()}
            for point in classify(pairs,centers,blocked,gates):
                points.append(dict(case=label,cores=case['cores'],axis=axis,**point))
    for n in sorted({p['cores'] for p in points}):
        for axis in AXES:
            for a in names:
                subset=[p for p in points if (p['cores'],p['axis'],p['arm'])==(n,axis,a)]
                for mode in ('observed','robust'):
                    valid=[p for p in subset if p[mode] is not None]
                    hits=sum(p[mode] for p in valid)
                    coverage.append(dict(cores=n,axis=axis,arm=a,mode=mode,planned=len(subset),
                                    eligible=len(valid),hits=hits,excluded=len(subset)-len(valid),
                                    fraction=hits/len(valid) if valid else None))
    return points,coverage


def classify(pairs, centers, blocked, gates, interval=bounds):
    names = sorted(pairs)
    rounds = range(len(pairs[names[0]]))
    for a in names:
        peers = [b for b in names if b!=a]
        better = [b for b in peers if dominates(centers[b],centers[a])]
        confirmed = []
        for b in better:
            # Intersection-union test, Bonferroni across ALL challengers of a.
            x,y = centers[b]
            u,v = centers[a]
            if x<=1.05*u and v<=1.05*y:
                continue
            wins = min(sum(bx>ax for (ax,_),(bx,_) in zip(pairs[a],pairs[b])),
                       sum(by<ay for (_,ay),(_,by) in zip(pairs[a],pairs[b])))
            if probability(wins,len(rounds))*len(peers) <= .05:
                confirmed.append(b)
        count = sum(not any(dominates(pairs[b][i],pair) for b in peers)
                    for i,pair in enumerate(pairs[a]))
        left,right = interval([p[0] for p in pairs[a]])
        low,high = interval([p[1] for p in pairs[a]])
        robust_block = blocked or next((v for v in gates if v != 'unresolved'
                                        and not v.startswith('observed:')), '')
        yield dict(arm=a,
             x=centers[a][0],y=centers[a][1],left=left,right=right,low=low,high=high,
             observed=None if blocked else not better,robust=None if robust_block else not confirmed,
             blocked=blocked,robust_block=robust_block,
             dominated_by='' if blocked else ' '.join(better),
             confirmed_by='' if robust_block else ' '.join(confirmed),
             hits=None if blocked else count,rounds=len(rounds))

def composite(plan, results, points):
    """Same tier, same eligible cases and equal log weights for every service."""
    names = sorted(plan['engines'])
    raw = {(r['case'],r['arm'],r['round']):r for r in results if r['arm'] in names}
    rounds = range(1,plan['rounds']+1)
    status = {(p['case'],p['axis']):p for p in points}
    groups, rows = [], []
    for cores in sorted({c['cores'] for c in plan['cases']}):
        cases = [c['name'] for c in plan['cases'] if c['cores']==cores]
        for axis in AXES:
            for mode in ('observed','robust'):
                reason = 'blocked' if mode=='observed' else 'robust_block'
                excluded = {}
                metrics = sorted({'ops_s',axis,'Pss'})
                for c in cases:
                    why = status[c,axis][reason] or status[c,'Pss'][reason]
                    if not why and any(raw[c,a,k][m]<=0 for a in names for k in rounds for m in metrics):
                        why = 'insufficient'
                    if why:
                        excluded[c] = why
                valid = [c for c in cases if c not in excluded]
                minimum = 1 if mode=='observed' else max(2,(len(cases)*plan.get('min_coverage',0)+99)//100)
                group = dict(cores=cores,axis=axis,mode=mode,included=valid,excluded=excluded,minimum=minimum)
                groups.append(group)
                if len(valid)<minimum:
                    continue

                def normalized(k=None):
                    values = {}
                    for m in metrics:
                        columns = {a:[] for a in names}
                        for c in valid:
                            v = {a:raw[c,a,k][m] if k else median(raw[c,a,j][m] for j in rounds)
                                 for a in names}
                            ref = (max if m=='ops_s' else min)(v.values())
                            for a in names:
                                columns[a].append(v[a]/ref)
                        values[m] = {a:100*geometric_mean(columns[a]) for a in names}
                    return values

                overall = normalized()
                sampled = [normalized(k) for k in rounds]
                centers = {a:(overall['ops_s'][a],overall[axis][a]) for a in names}
                pairs = {a:[(r['ops_s'][a],r[axis][a]) for r in sampled] for a in names}
                for p in classify(pairs,centers,'',[],lambda v:(min(v),max(v))):
                    if mode=='observed':
                        p.update(robust=None,confirmed_by='')
                    rows.append(dict(cores=cores,axis=axis,mode=mode,eligible=len(valid),
                                     planned=len(cases),memory=overall['Pss'][p['arm']],**p))
    return groups,rows
