import io
import unittest
from pathlib import Path

from .__main__ import CASES, coverage
from .concurrency import linearizable, transition
from .gate import COMPACT
from .wire import Push, ReplyError, pack, read


class SuiteTests(unittest.TestCase):
    def test_protocol(self):
        self.assertEqual(pack(["SET", b"\0", b""]), b"*3\r\n$3\r\nSET\r\n$1\r\n\0\r\n$0\r\n\r\n")
        wire = io.BytesIO(b">2\r\n+message\r\n$1\r\n\0\r\n*2\r\n-ERR no\r\n$-1\r\n")
        push = read(wire)
        self.assertIsInstance(push, Push)
        self.assertEqual(push, [b"message", b"\0"])
        error, missing = read(wire)
        self.assertIsInstance(error, ReplyError)
        self.assertIsNone(missing)

    def test_malformed(self):
        for data in (b"$3\r\nab", b"+bad\n", b":NaN\r\n", b"*999999999\r\n"):
            with self.assertRaises(ValueError):
                read(io.BytesIO(data))

    def test_dead_branch_does_not_pass(self):
        results = [dict(name="fake", targets=["SET", "GET"], exercised=["SET"], status="UNSUPPORTED")]
        rows = list(coverage({"NEW"}, results, {"DEL"}))
        self.assertEqual(
            {x[0]: x[2] for x in rows},
            {"SET": "REVIEW", "GET": "UNTESTED", "NEW": "UNTESTED", "DEL": "UNTESTED"},
        )

    def test_linearization(self):
        a = (0, 2, ("SET", "k", b"a", "NX"), b"OK")
        b = (1, 3, ("SET", "k", b"b", "NX"), b"OK")
        self.assertFalse(linearizable([a, b], b"b"))
        self.assertTrue(linearizable([a, (1, 3, ("GET", "k"), None)], b"a"))
        self.assertFalse(linearizable([a, (3, 4, ("GET", "k"), None)], b"a"))
        self.assertEqual(transition(b"a", ("SET", "k", b"b", "XX")), (b"b", b"OK"))

    def test_async_catalog(self):
        targets = set.union(*(v[1] for v in CASES.values()))
        catalog = Path(__file__).with_name("catalog.txt").read_text().split()
        critical = {k for k in catalog if k.startswith(("X", "PUBSUB|"))} - {"XGROUP", "XINFO"}
        critical.update(
            (
                "SUBSCRIBE PSUBSCRIBE SSUBSCRIBE PUBLISH SPUBLISH UNSUBSCRIBE "
                "PUNSUBSCRIBE SUNSUBSCRIBE BLPOP BRPOP BLMOVE BLMOVEM BRPOPLPUSH "
                "BLMPOP BZPOPMIN BZPOPMAX BZMPOP BZMOVE TS.READ"
            ).split()
        )
        self.assertEqual((critical | set(COMPACT)) - targets, set())

    def test_gap_inventory(self):
        gaps = set(Path(__file__).with_name("gaps.txt").read_text().split())
        self.assertEqual(len(gaps), 302)
        self.assertFalse(gaps - set.union(*(v[1] for v in CASES.values())))
