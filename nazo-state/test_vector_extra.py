"""Offline only, no server binaries or downloaded datasets."""

import sys
import time
import unittest
import tempfile
from pathlib import Path
import vector_extra as x


class Checks(unittest.TestCase):
    def test_schedule(self):
        ids = [i for e in range(3) for i, _ in x.schedule(e)]
        self.assertEqual(ids, [0, 1, 2, 2, 3, 4, 5, 6, 7, 8, 8, 9, 10, 11])
        self.assertEqual(len(x.cases(None, True, [1, 12])), 6)
        self.assertEqual(len(x.cases(256, True, [1, 12])), 8)
        self.assertEqual(
            x.choose(
                [
                    dict(ef=None, recall=0.8, p99_us=1),
                    dict(ef=256, recall=0.96, p99_us=9),
                ]
            ),
            256,
        )
        self.assertRaises(ValueError, x.deadline_ns, 0, 5)
        start = time.time_ns()
        self.assertEqual(x.deadline_ns(start, 5) - start, 18000 * 10**9)

    def test_filter_and_quality(self):
        from unittest.mock import Mock

        idx = Mock(api="ft")
        idx.query.return_value = ("FT.SEARCH", "index", "*=>[KNN 10 @v $q]")
        self.assertEqual(
            x.filtered_frame(idx, b"x")[2], "(@bucket:{keep})=>[KNN 10 @v $q]"
        )
        idx.keys = dict.fromkeys(range(20))
        idx.prefix = "x:"
        idx.c.side_effect = [1, 1, [2], []]
        idx.decode.return_value = [1]
        with self.assertRaisesRegex(ValueError, "filter leaked"):
            x.tag(idx, b"x")
        self.assertEqual(
            x.choose([dict(ef=None, recall=0.8), dict(ef=512, recall=0.91)]), 512
        )

    def test_relocation(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "server"
            path.write_bytes(b"fixture")
            sha = x.digest(path)

            def engine(p):
                return dict(
                    project="a", argv=[p, "{port}"], distribution=dict(files={p: sha})
                )

            prior = {"a": engine("/old/server")}
            obj = x.locked_engine(prior["a"])
            old = dict(
                servers={
                    "a": dict(
                        binary=sha,
                        args=x.vr.hashlib.sha256(x.canonical(obj)).hexdigest(),
                    )
                }
            )
            new = x.locked_engine(engine(str(path)))
            self.assertFalse(x.needs_glove("a", new, old, {"a"}, prior))
            self.assertTrue(x.needs_glove("a", new, old, set(), prior))
            new["argv"].append("changed")
            self.assertTrue(x.needs_glove("a", new, old, {"a"}, prior))

    @unittest.skipUnless(sys.platform == "linux", "Linux fixture")
    def test_mixed_and_queries(self):
        import numpy as np
        import test_vectors

        docs = np.asarray(list(x.v.corpus(14, 612, 4)), dtype="<f4")
        data = x.vr.ground_truth(docs[:100], docs[100:], 512, 10)
        engine = dict(
            argv=[
                sys.executable,
                str(Path(test_vectors.__file__).resolve()),
                "fixture",
                "{port}",
            ],
            module_hashes={},
        )
        with tempfile.TemporaryDirectory() as d, x.vr.service(
            engine, [min(x.os.sched_getaffinity(0))], Path(d)
        ) as (proc, port), x.closing(x.v.Client(port, "test", x.v.Silent(), 10)) as c:
            idx = x.v.Index(c, "vsim", 4)
            for i, row in enumerate(data[0]):
                idx.put(i, row)
            seed, order = next(x.schedule(0))
            record = x.mixed(idx, data, seed, order)
            self.assertEqual(x.mixed_score(data, seed, order, record)["recall"], 1)
            self.assertGreaterEqual(record["elapsed_ns"], 3_000_000_000)
            self.assertGreaterEqual(len(record["references"]),3072)
            self.assertRaises(ValueError,x.mixed_score,data,seed,order,dict(record,elapsed_ns=2999999999))
            record["neighbors"][0][0] = record["neighbors"][0][1]
            self.assertRaises(ValueError, x.mixed_score, data, seed, order, record)
            other = x.vr.ground_truth(docs[:100], docs[100:], 512, 100)
            rows = x.queries(idx, proc, port, other, 0, 1, None)
            for (seed, _), row in zip(x.schedule(0), rows, strict=True):
                x.audit_window(
                    x.expand(row), dict(expected=other[2], ties=other[3], count=100, **x.LIMITS), 1, seed
                )
                self.assertEqual(row["recall"], 1)
