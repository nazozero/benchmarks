import io
import unittest
from pathlib import Path

from .__main__ import CASES, coverage
from .concurrency import linearizable, transition
from .gate import COMPACT
from .wire import Push, ReplyError, pack, read


class SuiteTests(unittest.TestCase):
    def test_mutant_behaviors(self):
        from types import SimpleNamespace
        from unittest.mock import Mock

        from .commands import expiry, msetex
        from .concurrency import snapshot
        from .wire import eq

        self.assertFalse(linearizable([(1, 2, ("DEL", "k"), False)], None))
        client = Mock()
        client.side_effect = lambda op, *args: (b"100", b"0") if op == "TIME" else -1
        with self.assertRaises(AssertionError):
            msetex(SimpleNamespace(db=client))

        # A KEEPTTL implementation shortens the absolute deadline by one second.
        client.side_effect = lambda op, *args: {"TTL": 120, "PTTL": 9000, "PEXPIRETIME": 110000}[op]
        def check(q, expected):
            if q == "PEXPIRETIME k":
                eq(109000, expected)
        client.check.side_effect = check
        with self.assertRaisesRegex(AssertionError, "110000"):
            expiry(SimpleNamespace(db=client))

        for value in (b"initial", b"invented"):
            client = Mock(return_value=[value, value])
            t = SimpleNamespace(db=client, client=lambda: client, trace=Mock(),
                                options=SimpleNamespace(messages=1))
            with self.assertRaises(AssertionError):
                snapshot(t)

    def test_contract_comparison(self):
        from .compare import check_contracts

        plan = dict(sources={}, catalog_sha256="a", contract_only=True,
                    selected=["profile.a"], seed=1, messages=4, steps=9, soak_seconds=3,
                    timeout=5, deadline=10, profile={"scenarios": {"a": [{"expect": 1}]}})
        check_contracts([plan, dict(plan, label="other")])
        for delta in (dict(seed=2), dict(selected=[]), dict(sources={"x": "y"}),
                      dict(profile={"not_applicable": {"profile.a": "excluded"}, **plan["profile"]}),
                      dict(profile={"scenarios": {"a": [{"expect": True}]}})):
            with self.assertRaises(ValueError):
                check_contracts([plan, {**plan, **delta}])

    def test_recovery_prefix(self):
        from .storage import recovered_writes

        self.assertEqual(recovered_writes([b"0", b"0", None, None]), 1)
        self.assertEqual(recovered_writes([b"31", b"31", b"32", None]), 64)
        for state in ([b"2", b"3", b"3", None], [b"3", b"3", b"1", None],
                      [b"3", b"3", b"4", b"yes"]):
            with self.assertRaises(AssertionError):
                recovered_writes(state)

    def test_unsynced_setup_loss(self):
        from tempfile import TemporaryDirectory
        from unittest.mock import Mock, patch

        from .harness import Unverified

        with TemporaryDirectory() as folder, patch("correctness.storage.after_crash"):
            t = Mock(folder=Path(folder))
            client = t.node.return_value.db
            # Redis everysec observed only the first SET after SIGKILL.
            client.side_effect = [[[1, [1, 2]]], [None, None, None, b"yes"], [None, None], []]
            with self.assertRaisesRegex(Unverified, "during setup"):
                CASES["storage.crash-everysec"][0](t)
            client.side_effect = [[[1, [1, 2]]], [None, None, None, b"yes"]]
            with self.assertRaises(AssertionError):
                CASES["storage.crash-always"][0](t)

    def test_storage_barrier_scope(self):
        from .profiles import storage_status

        cfg = {"modes": {"no": []}}
        for kind in ("basic", "crash"):
            self.assertIsNone(storage_status(cfg, kind + "-no"))
            self.assertEqual(storage_status(cfg, kind + "-synced-no")[0], "UNVERIFIED")
            self.assertIsNone(storage_status({**cfg, "barriers": {"no": {}}}, kind + "-synced-no"))

    def test_non_redis_contract(self):
        import json
        import subprocess
        import sys
        from tempfile import TemporaryDirectory

        # No COMMAND, PING, HELLO or Redis keyspace. A Redis-reserved name is valid here.
        with TemporaryDirectory() as work:
            root = Path(work)
            server = root / "server.py"
            server.write_text(
                "import socket, sys\n"
                "with socket.create_server(('127.0.0.1', int(sys.argv[1]))) as s:\n"
                "    c, _ = s.accept()\n"
                "    f = c.makefile('rb')\n"
                "    for reply in (b'+OK\\r\\n', b'$2\\r\\n\\x00\\xff\\r\\n'):\n"
                "        n = int(f.readline()[1:])\n"
                "        args = [f.read(int(f.readline()[1:]) + 2)[:-2] for _ in range(n)]\n"
                "        assert args == [b'EVAL', b'\\x00\\xff']\n"
                "        c.sendall(reply)\n"
                "    f.read()\n"
            )
            profile = root / "contract.json"
            send = ["EVAL", {"hex": "00ff"}]
            profile.write_text(json.dumps({"scenarios": {"binary": [
                {"send": send, "expect": "OK"},
                {"send": send, "wire_hex": "24320d0a00ff0d0a"}]}}))
            out = root / "run"
            subprocess.run([sys.executable, "-B", "-m", "correctness", "--offline", "--contract-only",
                            "--profile", profile, "--out", out, "--", sys.executable,
                            server, "{port}"], check=True, capture_output=True,
                           cwd=Path(__file__).resolve().parents[1], timeout=15)
            self.assertEqual(json.loads((out / "summary.json").read_text())["cases"], {"PASS": 1})
            self.assertIn("EVAL,unknown,PASS", (out / "coverage.csv").read_text())
            self.assertNotIn("COMMAND", (out / "coverage.csv").read_text())
            self.assertFalse((out / "public").exists())
            from .gate import verify
            verify(out)
            with self.assertRaisesRegex(ValueError, "not publishable"):
                verify(out, formal=True)

    def test_timeout_without_client_list(self):
        from types import SimpleNamespace
        from unittest.mock import Mock, patch

        run = CASES["blocking.timeout-blpop"][0]
        w = Mock()
        t = SimpleNamespace(client=lambda: w, db=Mock())
        w.recv.return_value = None
        with patch("correctness.blocking.time.monotonic", side_effect=[0, .08, 1, 1.24, 2, 2.45]):
            samples = run(t)["samples"]
        self.assertEqual([s["requested_ms"] for s in samples], [80, 200, 450])
        self.assertAlmostEqual(samples[1]["observed_ms"], 240)
        self.assertEqual(w.check.call_count, 3)
        w.check.assert_called_with("PING", b"PONG")
        t.db.check.assert_called_with("LPOP k", b"after")
        for elapsed, reply in ((0.01, None), (1.5, None), (0.08, [])):
            w.recv.return_value = reply
            with patch("correctness.blocking.time.monotonic", side_effect=[0, elapsed]):
                with self.assertRaises(AssertionError):
                    run(t)

    def test_backlog_claim_shapes(self):
        from .endurance.stream import claim_page

        for page in ([b"0-0", []], [b"0-0", [], []]):
            self.assertEqual(claim_page(page), (b"0-0", []))
        for page in ([], [b"0-0"], [b"0-0", [], [b"1-0"]], [b"0-0", [], [], []],
                     [1, []], [b"0-0", None], [b"0-0", [1] * 65]):
            with self.assertRaises(AssertionError):
                claim_page(page)

    def test_allocator_diagnostics(self):
        from types import SimpleNamespace
        from .harness import Unverified
        from .remaining import allocator

        allocator(SimpleNamespace(db=lambda *args: b"allocated: 123"))
        with self.assertRaises(Unverified):
            allocator(SimpleNamespace(db=lambda *args: b"no per-arena stats."))
        with self.assertRaises(AssertionError):
            allocator(SimpleNamespace(db=lambda *args: b""))

    def test_negative_guards(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from .wire import Client

        for name, expected in (("admin.module-load", "ERR Error loading the extension."),
                               ("admin.module-unload", "ERR Error unloading module: no such module"),
                               ("backup.idle-seal", "ERR No backup ready to seal")):
            client = Mock()
            client.error = lambda command, prefix: Client.error(client, command, prefix)
            run = CASES[name][0]
            client.side_effect = [ReplyError(expected), [b"state", b"idle"]]
            run(SimpleNamespace(db=client))
            client.side_effect = ReplyError("NOPERM denied")
            with self.assertRaises(ReplyError):
                run(SimpleNamespace(db=client))
            client.side_effect = None
            client.return_value = b"OK"
            with self.assertRaises(AssertionError):
                run(SimpleNamespace(db=client))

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
            self.assertIsNone(applicability(spec, "backup.lifecycle"))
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
