import unittest

from pareto import analyze, AXES


class Frontier(unittest.TestCase):
    def run_case(self, series, flag='unresolved'):
        plan = dict(engines=dict.fromkeys(series), rounds=10, cases=[dict(name='test',cores=4)])
        decision = dict(case='test',ops_s=flag,**dict.fromkeys(AXES,'unresolved'))
        rows = [dict(case='test',arm=a,round=k,ops_s=x,**dict.fromkeys(AXES,y))
                for a,values in series.items() for k,(x,y) in enumerate(values,1)]
        rows.append(dict(case='test',arm='AA',round=1,ops_s=999999))
        points,coverage=analyze(plan,rows[::-1],[decision])
        return {p['arm']:p for p in points if p['axis']=='p99_us'},coverage

    def test_ties_tradeoffs_and_dominance(self):
        p,_=self.run_case(dict(A=[(100,10)]*10,B=[(100,10)]*10,C=[(120,15)]*10,
                               D=[(90,20)]*10,E=[(100,12)]*10))
        self.assertEqual({k for k,v in p.items() if v['observed']},set('ABC'))
        self.assertFalse(p['D']['robust'])
        self.assertEqual(p['D']['confirmed_by'],'A B C E')
        self.assertTrue(p['E']['robust'])  # no strict throughput advantage
        self.assertEqual(p['D']['hits'],0)

    def test_instability_and_effect_floor(self):
        p,_=self.run_case(dict(A=[(120,8)]*8+[(80,12)]*2,B=[(100,10)]*10))
        self.assertEqual((p['A']['hits'],p['B']['hits']),(8,2))
        self.assertFalse(p['B']['observed'])
        self.assertTrue(p['B']['robust'])
        self.assertEqual((p['A']['left'],p['A']['right']),(80,120))
        p,_=self.run_case(dict(A=[(101,99)]*10,B=[(100,100)]*10))
        self.assertTrue(p['B']['robust'])

    def test_quality_and_single(self):
        for names,flag in [('A','unresolved'),('AB','failed')]:
            p,c=self.run_case({k:[(1,1)]*10 for k in names},flag)
            self.assertIsNone(p['A']['hits'])
            self.assertTrue(all(r['eligible']==0 and r['fraction'] is None for r in c))
        for flag in ('unpaired','insufficient','noisy','config_unverified','source_unverified',
                     'client_or_window','client_scaling'):
            p,c=self.run_case(dict(A=[(1,1)]*10,B=[(2,2)]*10),flag)
            self.assertTrue(p['A']['observed'])
            self.assertIsNone(p['A']['robust'])
            self.assertEqual(p['A']['robust_block'],flag)
            self.assertFalse(p['A']['confirmed_by'])

    def test_no_cross_tier_or_control(self):
        plan=dict(engines={'a':{},'b':{}},rounds=10,cases=[dict(name=k,cores=n) for k,n in [('x',1),('y',4),('z',4)]])
        decisions=[dict(case=c,ops_s='noisy' if c=='z' else 'unresolved',**dict.fromkeys(AXES,'unresolved')) for c in 'xyz']
        rows=[dict(case=c,arm=a,round=k,ops_s=10 if (c=='x')==(a=='a') else 20,
                   **dict.fromkeys(AXES,10)) for c in 'xyz' for a in 'ab' for k in range(1,11)]
        _,coverage=analyze(plan,rows,decisions)
        groups=[r for r in coverage if r['mode']=='observed' and r['arm']=='a' and r['axis']=='Pss']
        self.assertEqual([(r['cores'],r['hits'],r['eligible'],r['planned']) for r in groups],[(1,0,1,1),(4,2,2,2)])
        with self.assertRaises(ValueError):
            analyze(plan,rows+rows[:1],decisions)
        with self.assertRaises(ValueError):
            analyze(plan,rows[:-1],decisions)


class Composite(unittest.TestCase):
    def fixture(self, multiplier=1, blocked=False, minimum=0):
        from pareto import composite
        plan=dict(engines={'a':{},'b':{}},rounds=10,min_coverage=minimum,
                  cases=[dict(name=c,cores=1 if c=='solo' else 4) for c in ['x','y','bad','solo']])
        rows=[]
        flags=[]
        for c in ('x','y','bad','solo'):
            flags.append(dict(case=c,ops_s='failed' if c=='bad' or blocked else 'unresolved',
                              **dict.fromkeys(AXES,'unresolved')))
            for a in ('a','b'):
                rate,cost,mem = ((100,2,4) if a=='a' else (25,1,1)) if c=='x' else (
                    (5,1,1) if a=='a' else (20,2,4))
                for k in range(1,11):
                    r=dict(case=c,arm=a,round=k,ops_s=rate*(multiplier if c=='x' else 1),
                           **dict.fromkeys(AXES,cost))
                    r['Pss']=mem
                    rows.append(r)
        points,_=analyze(plan,rows,flags)
        return composite(plan,rows[::-1],points)

    def test_equal_weights_normalization_and_ties(self):
        groups,rows=self.fixture()
        self.assertEqual(rows,self.fixture(1000000)[1])
        for p in rows:
            if p['cores']==1:
                self.assertEqual((p['mode'],p['eligible'],p['planned']),('observed',1,1))
                continue
            self.assertEqual((p['cores'],p['eligible'],p['planned']),(4,2,3))
            self.assertAlmostEqual(p['x'],50)
            self.assertAlmostEqual(p['memory'],200)
            if p['axis']=='p99_us':
                self.assertAlmostEqual(p['y'],100*2**.5)
            self.assertTrue(p['observed'])
            self.assertEqual(p['hits'],10)
        for g in groups:
            if g['cores']==4:
                self.assertEqual(g['excluded'],{'bad':'failed'})
                self.assertEqual(g['included'],['x','y'])

    def test_partial_coverage(self):
        groups,rows=self.fixture(minimum=80)
        self.assertEqual({(r['cores'],r['mode']) for r in rows},{(1,'observed'),(4,'observed')})
        self.assertEqual({g['mode']:g['minimum'] for g in groups if g['cores']==4},
                         {'observed':1,'robust':3})

    def test_no_fabricated_composite(self):
        groups,rows=self.fixture(blocked=True)
        self.assertFalse(rows)
        self.assertTrue(all(not g['included'] for g in groups))

    def test_strict_joint_improvement(self):
        from pareto import composite
        plan=dict(engines={'a':{},'b':{}},rounds=10,cases=[dict(name=c,cores=8) for c in 'xy'])
        flags=[dict(case=c,ops_s='unresolved',**dict.fromkeys(AXES,'unresolved')) for c in 'xy']
        rows=[dict(case=c,round=k,arm=a,ops_s=200 if a=='a' else 100,
                   **dict.fromkeys(AXES,1 if a=='a' else 2))
              for c in 'xy' for k in range(1,11) for a in 'ab']
        points,_=analyze(plan,rows,flags)
        _,aggregate=composite(plan,rows,points)
        self.assertTrue(all(not p['robust'] and p['confirmed_by']=='a'
                            for p in aggregate if p['mode']=='robust' and p['arm']=='b'))
        flags[0]['Pss']='unpaired'
        points,_=analyze(plan,rows,flags)
        _,aggregate=composite(plan,rows,points)
        self.assertEqual({p['mode'] for p in aggregate},{'observed'})
