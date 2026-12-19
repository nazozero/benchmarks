import copy
import json
from pathlib import Path
import tempfile
import unittest
from verify import histogram, check_output, audit
from accept import rows_for


class RejectionTests(unittest.TestCase):
    def test_low_population_must_not_expose_p999(self):
        h={'samples':99,'p50_ns':4,'p95_ns':4,'p99_ns':4,'p999_ns':4}
        with self.assertRaises(ValueError):histogram(h,[[4,99]],99)
        h['p999_ns']=None;histogram(h,[[4,99]],99)

    def test_empty_has_no_tail(self):
        h={'samples':0,'p50_ns':None,'p95_ns':None,'p99_ns':None,'p999_ns':None}
        histogram(h,[],0)
        h['p95_ns']=0
        with self.assertRaises(ValueError):histogram(h,[],0)

    def test_bucket_sum_and_order(self):
        h={'samples':100000,'p50_ns':4,'p95_ns':4,'p99_ns':4,'p999_ns':4}
        histogram(h,[[4,100000]],100000)
        with self.assertRaises(ValueError):histogram(h,[[4,99999]],100000)
        with self.assertRaises(ValueError):histogram(h,[[5,1],[4,99999]],100000)

    def test_quantile_cannot_be_copied_from_other_pass(self):
        h={'samples':100000,'p50_ns':4,'p95_ns':4,'p99_ns':99,'p999_ns':99}
        with self.assertRaises(ValueError):histogram(h,[[4,100000]],100000)

    def test_missing_or_false_schema_fails(self):
        row=rows_for('smoke')[0]
        self.assertTrue(check_output(row,[{}],4)['errors'])
        self.assertTrue(check_output(row,[],4)['errors'])

    def test_nonfinite_is_rejected(self):
        row=rows_for('smoke')[0]
        self.assertTrue(check_output(row,[{'x':float('nan')}],4)['errors'])

    def test_plan_has_unique_ids_and_official_references(self):
        for suite in ['smoke','core','size','tuning','pipeline','durable','open','observer']:
            rows=rows_for(suite)
            self.assertEqual(len(rows),len({r['id'] for r in rows}))
            self.assertTrue(all(r['engine'] in ['nazo','kevy','redis','valkey','noop','nazo+kevy'] for r in rows))
            if suite=='durable':self.assertTrue(all(r['work']=='changing_write' and r['durability']=='durable' for r in rows))

    def test_roles_cannot_borrow_total_sample_count(self):
        h={'samples':40000,'p50_ns':4,'p95_ns':4,'p99_ns':4,'p999_ns':4}
        with self.assertRaises(ValueError):histogram(h,[[4,40000]],40000)

    def test_finite_plans(self):
        self.assertEqual(len(rows_for('core')),640)
        self.assertEqual(len(rows_for('durable')),160)
        self.assertEqual(len(rows_for('open')),150)
        self.assertEqual(len(rows_for('observer')),4)

    def test_empty_or_duplicate_campaign_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'plan.json'
            for plan in [{'schema':'acceptance-plan-v1','rows':[]},
                         {'schema':'other','rows':[{'id':'one'}]},
                         {'schema':'acceptance-plan-v1','rows':[{'id':'one'},{'id':'one'}]}]:
                path.write_text(json.dumps(plan))
                with self.assertRaises(ValueError):audit(path)


if __name__=='__main__':unittest.main()
