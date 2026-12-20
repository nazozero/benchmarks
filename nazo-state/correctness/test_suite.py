import io
import unittest
from pathlib import Path

from .__main__ import CASES, coverage
from .concurrency import linearizable, transition
from .gate import COMPACT
from .wire import Push, ReplyError, pack, read


class SuiteTests(unittest.TestCase):
    def test_protocol(self):
        self.assertEqual(
            pack(["SET", b"\0", b""]), b"*3\r\n$3\r\nSET\r\n$1\r\n\0\r\n$0\r\n\r\n"
        )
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
        results = [
            dict(
                name="fake",
                targets=["SET", "GET"],
                exercised=["SET"],
                status="UNSUPPORTED",
            )
        ]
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
        critical = {k for k in catalog if k.startswith(("X", "PUBSUB|"))} - {
            "XGROUP",
            "XINFO",
        }
        critical.update(
            (
                "SUBSCRIBE PSUBSCRIBE SSUBSCRIBE PUBLISH SPUBLISH UNSUBSCRIBE "
                "PUNSUBSCRIBE SUNSUBSCRIBE BLPOP BRPOP BLMOVE BLMOVEM "
                "BLMPOP BZPOPMIN BZPOPMAX BZMPOP BZMOVE TS.READ"
            ).split()
        )
        self.assertEqual((critical | set(COMPACT)) - targets, set())

    def test_gap_inventory(self):
        gaps = set(Path(__file__).with_name("gaps.txt").read_text().split())
        self.assertEqual(len(gaps), 302)
        from .visibility import deprecated

        self.assertFalse(
            {x for x in gaps if not deprecated(x)}
            - set.union(*(v[1] for v in CASES.values()))
        )

    def test_profiles(self):
        from types import SimpleNamespace

        from .profiles import applicability

        for adapter, wal, aof in (
            ("nazo", True, False),
            ("redis", False, True),
            ("valkey", False, True),
        ):
            spec = SimpleNamespace(engine=adapter, profile={})
            self.assertEqual(applicability(spec, "storage.checkpoint") is None, wal)
            self.assertEqual(applicability(spec, "storage.waitaof") is None, aof)
            self.assertIsNone(applicability(spec, "storage.fault-always-eio"))
            self.assertIsNone(applicability(spec, "command.strings"))
        generic = SimpleNamespace(engine="resp", profile={})
        self.assertEqual(applicability(generic, "storage.waitaof")[0], "UNVERIFIED")
        self.assertIsNone(applicability(generic, "replication.applied"))

    def test_capability_evidence(self):
        from .__main__ import command_status

        unsupported = dict(
            status="UNSUPPORTED", exercised=["GET", "SET"], rejected_request="SET"
        )
        skipped = dict(status="N/A", exercised=[])
        passed = dict(status="PASS", exercised=["GET", "SET"])
        self.assertEqual(command_status("GET", [unsupported]), "REVIEW")
        self.assertEqual(command_status("SET", [unsupported]), "UNSUPPORTED")
        self.assertEqual(command_status("SET", [skipped]), "N/A")
        self.assertEqual(command_status("GET", [passed, skipped]), "PASS")
        self.assertEqual(command_status("SET", [passed, unsupported]), "PARTIAL")

    def test_custom_profile(self):
        from .profiles import add_scenario

        registry = {}
        add_scenario(registry, "counter", [{"send": ["incr", "a"], "expect": 1}])
        self.assertEqual(registry["profile.counter"][1], {"INCR"})
        with self.assertRaises(ValueError):
            add_scenario(
                registry, "../invalid", [{"send": ["GET", "a"], "expect": None}]
            )
        with self.assertRaises(ValueError):
            add_scenario(registry, "empty", [])

    def test_declarative_roles(self):
        from types import SimpleNamespace

        from .harness import free_port
        from .lab import cluster_ports
        from .profiles import applicability, preset, validate

        for engine in ("redis", "valkey", "nazo", "kividb"):
            validate(preset(engine))
        spec = preset("kividb")
        opts = SimpleNamespace(engine="resp", profile=spec, sentinel_bin=None)
        self.assertIsNone(applicability(opts, "cluster.ask"))
        self.assertIsNone(applicability(opts, "storage.fault-always-full"))
        self.assertEqual(applicability(opts, "sentinel.crash")[0], "UNVERIFIED")
        opts.sentinel_bin = "/opt/example"
        self.assertIsNone(applicability(opts, "sentinel.crash"))
        spec["sentinel"] = False
        self.assertEqual(applicability(opts, "sentinel.crash")[0], "N/A")
        port, bus = cluster_ports(free_port(), 10000)
        self.assertEqual(bus - port, 10000)

    def test_unsafe_storage_selection(self):
        from tempfile import TemporaryDirectory
        from types import SimpleNamespace

        from .harness import Unverified
        from .profiles import validate
        from .storage import log_file

        for path in ("/tmp/shared", "../../data", ""):
            with self.assertRaises(ValueError):
                validate({"storage": {"log": path, "modes": {}}})
        with TemporaryDirectory() as d:
            opts = SimpleNamespace(profile={"storage": {"log": "*.aof"}})
            n = SimpleNamespace(work=Path(d), lab=SimpleNamespace(options=opts))
            for f in ("one", "two"):
                (n.work / (f + ".aof")).write_bytes(b"test")
            with self.assertRaises(Unverified):
                log_file(n)

    def test_public_scope(self):
        from types import SimpleNamespace

        from .visibility import selected_case, visible

        o = SimpleNamespace(
            only=[], include_internal=False, profile={"internal_commands": ["EXAMPLE"]}
        )
        for cmd in (
            "_FT.DEBUG|HELP",
            "SYNC",
            "RESTORE-ASKING",
            "XSETID",
            "EXAMPLE|SUB",
        ):
            self.assertFalse(visible(o, cmd))
        for cmd in ("JSON.DEBUG", "CLUSTER|NODES", "XADD"):
            self.assertTrue(visible(o, cmd))
        self.assertFalse(
            selected_case(o, "replication.sync", CASES["replication.sync"][1])
        )
        o.include_internal = True
        self.assertTrue(visible(o, "_FT.DEBUG|HELP"))

    def test_deprecated(self):
        from types import SimpleNamespace

        from .profiles import add_scenario
        from .visibility import deprecated, selected_case, visible

        o = SimpleNamespace(
            include_internal=True, profile={"deprecated_commands": ["OLD"]}
        )
        for name in ("OLD|SUB", "FT.CONFIG|GET", "QUIT", "CLUSTER|SLOTS", "HMSET"):
            self.assertFalse(visible(o, name))
        self.assertFalse(
            {cmd for _, targets in CASES.values() for cmd in targets if deprecated(cmd)}
        )
        self.assertTrue(visible(o, "CLUSTER|SHARDS"))
        o.only = []
        o.profile["deprecated_commands"].append("CUSTOM|LEGACY")
        for command in ("CLUSTER SLOTS", "CUSTOM LEGACY"):
            cases = {}
            add_scenario(
                cases,
                "old",
                [{"send": command.split(), "expect": []}],
                retired=o.profile["deprecated_commands"],
            )
            self.assertFalse(selected_case(o, "profile.old", cases["profile.old"][1]))

    def test_reject_malformed_frames(self):
        for raw in (
            b":1_0\r\n",
            b": 1\r\n",
            b":9223372036854775808\r\n",
            b"$+1\r\nx\r\n",
            b"+ok\rx\r\n",
            b",1_0\r\n",
            b"=3\r\ntxt\r\n",
            b"%2\r\n+k\r\n:1\r\n+k\r\n:2\r\n",
        ):
            with self.assertRaises(ValueError):
                read(io.BytesIO(raw))

    def test_mutated_reply(self):
        from types import SimpleNamespace

        from .oracles import exchange
        from .wire import eq

        c = SimpleNamespace(
            send=lambda *a: None, log=lambda *a: None, f=io.BytesIO(b"$2\r\nOK\r\n")
        )
        with self.assertRaises(AssertionError):
            exchange(c, ("SET", "x", "1"), b"+OK\r\n")
        with self.assertRaises(AssertionError):
            eq({b"n": True}, {b"n": 1})

    def test_report_data_is_inert(self):
        from tempfile import TemporaryDirectory

        from .tables import render

        with TemporaryDirectory() as d:
            path = Path(d) / "report.html"
            render(
                path,
                [
                    (
                        "Native API",
                        ["case", "status", "reason"],
                        [["test", "FAIL", "</script><script>bad()"]],
                    )
                ],
            )
            self.assertNotIn("</script><script>bad()", path.read_text())

    def test_public_catalog_reachable(self):
        from .visibility import internal

        public = set.union(
            *(v[1] for v in CASES.values() if not any(internal(c) for c in v[1]))
        )
        targets = set.union(*(v[1] for v in CASES.values()))
        self.assertFalse({c for c in targets - public if not internal(c)})

    def test_external_results_not_native(self):
        from tempfile import TemporaryDirectory
        from types import SimpleNamespace

        from .tables import report

        with TemporaryDirectory() as d:
            out = Path(d)
            (out / "plan.json").write_text('{"binary_sha256":"dummy"}')
            opts = SimpleNamespace(
                out=out,
                profile={"sentinel": {"external": True}},
                include_internal=False,
                include_lua=False,
                minimal=False,
                only=[],
                label="test",
            )
            rows = [["SENTINEL|MASTER", False, "PASS", 1, 1, 1, ""]]
            report(opts, [], rows)
            self.assertEqual(rows[0][2], "EXTERNAL")
