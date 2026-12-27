"""Offline fixture. No database or public benchmark data."""

import gzip
import json
import os
import socketserver
import sys
import tempfile
import unittest
from pathlib import Path

import attest
import vector_report as report
import vector_run as run
from correctness import vector, wire
from correctness.test_vector import Exact


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        while True:
            try:
                msg = wire.read(self.rfile)
            except (EOFError, ValueError, ConnectionError):
                return
            if not msg:
                return
            cmd = msg[0].decode()
            args = msg[1:]
            if cmd == "COMMAND":
                out = b"*1\r\n$-1\r\n"
            elif cmd == "CONFIG":
                out = wire.pack([b"appendfsync", b"always"])
            elif cmd == "PING":
                out = b"+PONG\r\n"
            else:
                if cmd == "DEL":
                    self.server.db.docs.clear()
                if cmd == "VSIM":
                    args[4] = int(args[4])
                try:
                    value = self.server.db(cmd, *args)
                    if cmd in ("VADD", "VREM", "DEL"):
                        Path("docs.json").write_text(
                            json.dumps(
                                {k.decode(): v for k, v in self.server.db.docs.items()}
                            )
                        )
                    out = (
                        b"$-1\r\n"
                        if value is None
                        else wire.pack(value)
                        if isinstance(value, (list, tuple))
                        else b":%d\r\n" % value
                    )
                except wire.ReplyError:
                    out = b"-ERR vector dimension\r\n"
            self.wfile.write(out)


class Checks(unittest.TestCase):
    def test_tie_credit(self):
        self.assertEqual(report.credit([1, 2], [1, 3], [1, [2, 3]]), 2)
        self.assertEqual(report.credit([1, 2], [2, 3], [1, [2, 3]]), 1)

    def test_replay_rejects_reversed_neighbors(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            hits = dict(hits=[[1, 0]], query_order=[0], recall=1)
            evidence = {"job": dict(status="ok", probes=[hits], series={})}
            (root / "results.json.gz").write_bytes(
                gzip.compress(json.dumps(evidence).encode())
            )
            with self.assertRaisesRegex(ValueError, "cosine order"):
                run.replay_neighbors(root, ([(1, 0), (0, 1)], [(1, 0)], [[0, 1]], {}))

    def test_index_cardinality(self):
        from types import SimpleNamespace

        for api, response in (
            ("ft", [b"num_docs", 4, b"indexing", 0]),
            ("idx", [[b"name", b"key", b"state", b"ready", b"entries", b"4"]]),
            ("vsim", 4),
        ):
            idx = SimpleNamespace(
                api=api, name="key", c=lambda *_, value=response: value
            )
            self.assertEqual(run.index_count(idx), 4)

    def test_targets(self):
        self.assertEqual(
            report.choose([dict(recall=0.97, p99_us=10), dict(recall=0.93, p99_us=5)]),
            {"0.9": 1, "0.95": 0, "0.99": None},
        )
        self.assertEqual(report.interval([5] * 12), [5, 5, 5])
        with self.assertRaises(ValueError):
            report.interval([1] * 11)

    @unittest.skipUnless(sys.platform == "linux", "Linux signing")
    def test_resume(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            save = run.journal(root, attest.keys(root), "plan")
            self.assertEqual(save("one", lambda: 1), 1)
            self.assertEqual(save("one", lambda: 2), 1)
            (root / "one.json").write_bytes(b"{}")
            with self.assertRaises(ValueError):
                save("one", lambda: 3)

    @unittest.skipUnless(sys.platform == "linux", "Linux isolated process")
    def test_transport(self):
        engine = dict(
            argv=[sys.executable, str(Path(__file__).resolve()), "fixture", "{port}"],
            module_hashes={},
        )
        cores = [min(os.sched_getaffinity(0))]
        with (
            tempfile.TemporaryDirectory() as d,
            run.service(engine, cores, Path(d)) as (proc, port),
        ):
            with run.closing(vector.Client(port, "fixture", vector.Silent(), 5)) as c:
                vector.check(c, "vsim")
                vector.boundary(c, "vsim")
                with run.closing(vector.Index(c, "vsim", 4)) as idx:
                    docs = list(vector.corpus(42, 12, 4))
                    for i, x in enumerate(docs):
                        idx.put(i, x)
                    queries = docs[:4]
                    expected = vector.truth(docs, queries, 3)
                    commands = [idx.query(q, 3, 16) for q in queries]
                    with run.pool_for(port, 2) as pool:
                        result = run.window(
                            pool,
                            2,
                            idx,
                            commands,
                            list(range(4)),
                            docs,
                            queries,
                            expected,
                            proc,
                        )
                        self.assertEqual(result["recall"], 1)

    @unittest.skipUnless(sys.platform == "linux", "Linux crash fixture")
    def test_crash(self):
        engine = dict(
            argv=[sys.executable, str(Path(__file__).resolve()), "fixture", "{port}"],
            project="nazo",
            module_hashes={},
        )
        with tempfile.TemporaryDirectory() as d:
            recovery = run.recovery(
                engine, [min(os.sched_getaffinity(0))], Path(d) / "crash", "vsim"
            )
            self.assertEqual(recovery["status"], "passed")

    @unittest.skipUnless(sys.platform == "linux", "offline OpenSSL")
    def test_signed_matrix(self):
        import random

        from suite import digest

        def record(r=None):
            order = list(range(128)) if r is None else list(range(128, 512))
            if r is not None:
                order *= 8
                random.Random(2026 + r).shuffle(order)
            n = len(order)
            return dict(
                query_order=order,
                hits=[list(range(10))] * n,
                latency_ns=[1000] * n,
                elapsed_ns=10000000,
                workers=[[0, 10000000, 5000000]],
                qps=n * 100,
                recall=1,
                p50_us=1,
                p95_us=1,
                p99_us=1,
                pss_kib=42,
                client_busy=50,
                limited=False,
                server_cpu_ns=1000000,
                server_cores=0.1,
            )

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            key = attest.keys(root)
            plan = dict(
                protocol="resp-vector-v2",
                repeats=8,
                ties={},
                signer=digest(root / "signer.pem"),
                expected=[list(range(10))] * 512,
                count=12,
                dataset="a" * 64,
                dim=4,
                metric="cosine",
                k=10,
                rounds=12,
                stability_seconds=300,
                formal=False,
                environment=dict(server=[0], client=[1]),
                servers={"fixture": {}},
                jobs={"1-fixture": ["fixture", 1]},
                clients=[1],
                order=["1-fixture"],
            )
            run.signed(root, "plan", plan, key, False)
            probes = [record()] + [dict(unsupported=True, recall=-1)] * 3
            series = dict(
                rounds=[record(r) for r in range(12)],
                controls=[record(r) for r in report.CONTROLS],
            )
            results = {
                "1-fixture": dict(
                    status="ok",
                    api="ft",
                    build=dict(
                        epoch=0,
                        indexed=12,
                        load_and_probe_ns=2,
                        insert_ns=1,
                        pss_kib=1,
                        sampled_peak_pss_kib=2,
                    ),
                    recovery=dict(
                        status="passed", confirmation="config", restart_and_verify_ns=1
                    ),
                    probes=probes,
                    selection=report.choose(probes),
                    series={"0": {"1": series}},
                    stability=dict(
                        blocks=[dict(count=1, seconds=10, recall=1, p99_us=1)] * 30
                    ),
                )
            }
            item = results["1-fixture"]
            item["builds"] = [dict(item["build"], epoch=i) for i in range(3)]
            run.checkpoint.write(
                root / "results.json.gz", gzip.compress(run.canonical(results), mtime=0)
            )
            run.signed(
                root,
                "COMPLETE",
                dict(
                    plan=digest(root / "plan.json"),
                    results=digest(root / "results.json.gz"),
                    start=1,
                    end=2,
                ),
                key,
                False,
            )
            self.assertEqual(
                report.verify(root, False)[0]["targets"], list(report.TARGETS)
            )
            with self.assertRaises(ValueError):
                report.verify(root, True)
            with self.assertRaises((ValueError, FileNotFoundError)):
                report.stage(root, root / "export")
            self.assertFalse((root / "export").exists())
            import shutil
            from unittest.mock import patch

            src = root / "web"
            dst = root / "out"
            src.mkdir()
            dst.mkdir()

            def stub_stage(_, folder):
                folder.mkdir()
                for f in ("plan.json", "results.json.gz"):
                    shutil.copyfile(root / f, folder / f)
                return report.verify(root, False)

            (src / "vector").mkdir()
            with patch.object(report, "stage", stub_stage):
                report.render(src, dst)
            self.assertIn("Recall@10", (dst / "vectors.html").read_text())
            changed = record(1)
            changed["qps"] += 1
            with self.assertRaises(ValueError):
                report.audit_window(changed, plan, 1, 1)
            series["rounds"].pop()
            with self.assertRaises(ValueError):
                report.summary(series["rounds"], series["controls"])
            (root / "results.json.gz").write_bytes(b"{}")
            with self.assertRaises(ValueError):
                report.verify(root, False)

    def test_hdf5(self):
        try:
            import h5py
            import numpy as np
        except ImportError:
            self.skipTest("requires h5py")
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "tiny.h5"
            docs = list(vector.corpus(123, 45, 6))
            with h5py.File(path, "w") as f:
                f.attrs["distance"] = "angular"
                f["train"] = np.asarray(docs[:40])
                f["test"] = np.asarray(docs[40:])
            self.assertEqual(
                run.dataset(path, 5, 10)[2], vector.truth(docs[:40], docs[40:], 10)
            )


if __name__ == "__main__" and sys.argv[1:2] == ["fixture"]:
    with socketserver.ThreadingTCPServer(
        ("127.0.0.1", int(sys.argv[2])), Handler
    ) as server:
        server.db = Exact()
        if Path("docs.json").exists():
            server.db.docs = {
                k.encode(): v
                for k, v in json.loads(Path("docs.json").read_bytes()).items()
            }
        server.serve_forever()
