"""Round-paired effects for balanced rounds."""
from itertools import combinations
from math import comb, exp, log
from statistics import median


def effects(rows, names, metric):
    values = {name: {r['round']: r[metric] for r in rows if r['arm'] == name} for name in names}
    sign = 1 if metric == 'ops_s' else -1
    n = len(values[next(iter(names))])
    # Narrowest symmetric order-statistic interval with at least 95% coverage.
    tail, index = 0, 0
    while 40*(tail+comb(n,index)) <= 2**n:
        tail += comb(n,index)
        index += 1
    for a, b in combinations(sorted(names), 2):
        if any(v <= 0 for name in (a,b) for v in values[name].values()):
            continue
        changes = sorted(sign*log(values[a][i]/values[b][i]) for i in range(1,n+1))
        center = median(changes)
        yield dict(metric=metric, a=a, b=b, paired_rounds=n,
                   advantage_ratio=exp(center), lower=exp(changes[index-1]), upper=exp(changes[-index]),
                   coverage=1-2*tail/2**n, log_mad=median(abs(x-center) for x in changes))


def winner(rows, names, metric):
    # One intersection-union test per candidate, then Bonferroni over candidates.
    sign = 1 if metric == 'ops_s' else -1
    values = {name: {r['round']: r[metric] for r in rows if r['arm'] == name} for name in names}
    n = len(values[next(iter(names))])
    for a in names:
        for b in names:
            if a == b:
                continue
            wins = sum(sign*log(values[a][i]/values[b][i]) > log(1.05) for i in range(1,n+1))
            p = sum(comb(n,k) for k in range(wins,n+1))/2**n
            if p*len(names) > .05:
                break
        else:
            return a
    return 'unresolved'
