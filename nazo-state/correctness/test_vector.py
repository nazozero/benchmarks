import math
import struct
import unittest
from types import SimpleNamespace

from .vector import Index, assess, benchmark, check, replay, truth
from .wire import ReplyError


class Exact:
    def __init__(self):
        self.docs = {}

    def __call__(self, cmd, *a):
        if cmd in ("FT.CREATE", "IDX.CREATE", "IDX.DROP", "FT.DROPINDEX"):
            return b"OK"
        if cmd == "COMMAND":
            return [None]
        if cmd == "PING":
            return b"PONG"
        if cmd == "VCARD":
            return len(self.docs)
        if cmd in ("VEMB", "HGET"):
            v = self.docs.get(a[1 if cmd=="VEMB" else 0])
            return struct.pack(f"<{len(v)}f", *v) if v and cmd=="HGET" else v
        if cmd == "DEL":
            for key in a:
                self.docs.pop(key, None)
            return len(a)
        if cmd == "VREM":
            del self.docs[a[-1]]
            return 1
        if cmd in ("HSET", "VADD"):
            key, raw = (a[0], a[2]) if cmd == "HSET" else (a[3], a[2])
            new = key not in self.docs
            self.docs[key] = struct.unpack(f"<{len(raw) // 4}f", raw)
            return int(new)
        if cmd == "FT.SEARCH":
            raw, k = (
                a[a.index("$q") + 1] if "$q" in a else a[a.index("PARAMS") + 3],
                a[a.index("LIMIT") + 2],
            )
        else:
            raw, k = a[2], a[4]
        if len(raw) != len(next(iter(self.docs.values()))) * 4:
            raise ReplyError("dimension mismatch")
        q = struct.unpack(f"<{len(raw) // 4}f", raw)

        def score(key):
            v = self.docs[key]
            return sum(x * y for x, y in zip(q, v)) / math.hypot(*v)

        keys = sorted(self.docs, key=score, reverse=True)[:k]
        if cmd == "IDX.QUERY":
            return [[key, 1 - score(key) / math.hypot(*q)] for key in keys]
        return [len(keys), *keys] if cmd == "FT.SEARCH" else keys


class VectorTests(unittest.TestCase):
    def test_wrong_distance_and_invisible_corruption(self):
        class Wrong(Exact):
            def __call__(self, cmd, *args):
                response = super().__call__(cmd, *args)
                if cmd == "IDX.QUERY":
                    return [[key, 0] for key, score in response]
                return response

        with self.assertRaisesRegex(AssertionError, "cosine distance"):
            check(Wrong(), "idx")
        db = Exact()
        idx = Index(db, "ft", 4, audit=True)
        idx.put(1, (7,1,0,0))
        db.docs[next(iter(db.docs))] = (7,1,.5,0)
        with self.assertRaises(AssertionError):
            idx.contents()

    def test_interfaces(self):
        args = SimpleNamespace(
            count=12, dim=4, k=3, seed=1, queries=6, rounds=2, recall=0.99
        )
        results = []
        for api in ("vsim", "idx", "ft"):
            check(Exact(), api)
            r = benchmark(Exact(), api, args)
            self.assertTrue(r["meets_recall"])
            self.assertEqual(r["median"]["recall"], 1)
            self.assertTrue(r["median"]["qps"] > 0)
            results.append(
                (
                    r["corpus_sha256"],
                    r["expected"],
                    [x["query_order"] for x in r["rounds"]],
                )
            )
        self.assertEqual(results[0], results[1])
        self.assertEqual(results[0], results[2])

    def test_replay(self):
        args = SimpleNamespace(
            count=8, dim=4, k=2, seed=1, queries=4, rounds=2, recall=0.95
        )
        r = benchmark(Exact(), "vsim", args)
        r["status"] = "passed"
        replay([r])
        with self.assertRaises(ValueError):
            replay([r, dict(r, k=1)])
        r["median"]["qps"] += 1
        with self.assertRaises(AssertionError):
            replay([r])
        r["rounds"].pop()
        with self.assertRaises(ValueError):
            replay([r])

    def test_invalid(self):
        idx = Index(Exact(), "vsim", 2)
        idx.keys = {b"a": 0, b"b": 1}
        for reply in [[b"a"], [b"a", b"a"], [b"a", b"x"], None]:
            with self.assertRaises((TypeError, ValueError)):
                idx.decode(reply, 2)

    def test_recall(self):
        data = [(3, 0), (1, 1), (-1, 0)]
        queries = [(1, 0)]
        want = truth(data, queries, 2)
        self.assertEqual(want, [[0, 1]])
        self.assertEqual(assess(data, queries, want, [[0, 2]]), 0.5)
        for hits in [[[1, 0]], [[0, 0]], [[0, -1]], [[0, 3]]]:
            with self.assertRaises((TypeError, ValueError)):
                assess(data, queries, want, hits)
