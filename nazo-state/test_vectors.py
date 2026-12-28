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
    @unittest.skipUnless(sys.platform == "linux", "Rust loopback fixture")
    def test_loader(self):
        import threading
        from types import SimpleNamespace
        import numpy as np

        class Sink(socketserver.StreamRequestHandler):
            def handle(self):
                while True:
                    try:
                        msg = wire.read(self.rfile)
                        if not msg:
                            return
                        if msg == [b"PING"]:
                            self.wfile.write(b"+PONG\r\n")
                            return
                        seen.append(msg)
                        if len(seen) == 33:
                            if bad is None:
                                return
                            self.wfile.write(bad)
                        else:
                            self.wfile.write(b":1\r\n")
                    except (EOFError, ConnectionError, ValueError):
                        return

        with (
            tempfile.TemporaryDirectory() as d,
            socketserver.ThreadingTCPServer(("127.0.0.1", 0), Sink) as srv,
        ):
            root = Path(d)
            run.build_loader(root)
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            self.addCleanup(srv.shutdown)
            for api in ("ft", "idx", "vsim", "xvsim"):
                extended = api == "xvsim"
                for bad in (b":1\r\n", b":0\r\n", None, b":1\r\n:1\r\n"):
                    seen = []
                    idx = SimpleNamespace(
                        name="vb",
                        prefix="vb:",
                        api="vsim" if extended else api,
                        keys={},
                        values=None,
                        metric=("XDISTANCE_METRIC", "COSINE") if extended else (),
                    )
                    n = 4097 if api == "ft" and bad == b":1\r\n" else 65
                    a = np.arange(n * 4, dtype="<f4").reshape(n, 4)
                    args = (
                        root / "vector-load",
                        idx,
                        srv.server_address[1],
                        a,
                        SimpleNamespace(pid=os.getpid()),
                    )
                    if bad != b":1\r\n":
                        with self.assertRaises((ValueError, BrokenPipeError)):
                            run.ingest(*args)
                        continue
                    run.ingest(*args)
                    self.assertEqual(len(seen), n)
                    for i, row in enumerate(a):
                        key = f"vb:{i}".encode()
                        self.assertEqual(idx.keys[key], i)
                        expected = [b"HSET", key, b"v", vector.blob(row)]
                        if idx.api == "vsim":
                            expected = [
                                b"VADD",
                                b"vb",
                                b"FP32",
                                vector.blob(row),
                                key,
                                b"NOQUANT",
                                *(x.encode() for x in idx.metric),
                            ]
                        self.assertEqual(seen[i], expected)

    def test_strict_block_validation(self):
        a = [(1, 0), (0, 1), (0, -1), (0, 0), (float("nan"), 0)]
        q = [(1, 0)]
        for bad in ([1, 0], [0, 0], [0, -1], [0, True], [0, 5], [0, 3], [0, 4], [0]):
            with self.assertRaises(ValueError):
                run.validate_neighbors(a, q, [[0, 1]], [0], [bad], {})
        self.assertEqual(
            run.validate_neighbors(a, q, [[0, 1]], [0], [[0, 2]], {"0": [1, [1, 2]]}), 1
        )
        docs = list(vector.corpus(44, 78, 16))
        qs = docs[:13]
        expected = vector.truth(docs, qs, 10)
        order = list(range(13)) * 42
        hits = [expected[i] for i in order]
        self.assertEqual(
            run.validate_neighbors(docs, qs, expected, order, hits, {}),
            vector.assess(docs, [qs[i] for i in order], hits, hits),
        )
        hits[-1] = hits[-1][::-1]
        with self.assertRaisesRegex(ValueError, "cosine order"):
            run.validate_neighbors(docs, qs, expected, order, hits, {})

    def test_build_rotation(self):
        import io
        from contextlib import nullcontext
        from unittest.mock import patch, MagicMock
        import numpy as np

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            loader = root / "vector-load"
            loader.write_bytes(b"stub")
            inputs = (np.ones((12, 4)), np.ones((512, 4)), [[*range(10)]] * 512, {})
            plan = dict(
                order=["1-mock"],
                jobs={"1-mock": ["mock", 1]},
                environment={"server": [0]},
                servers={"mock": {"binary": run.digest(loader)}},
                clients=[1, 2],
                repeats=8,
                loader={"binary": run.digest(loader)},
            )
            idx = MagicMock()
            idx.query.return_value = ["VSIM"]

            def window(pool, clients, index, candidate, order, *args):
                return dict(recall=1, p99_us=1, order=order)

            errors = {}
            out = io.BytesIO()
            with (
                patch.object(
                    run, "service", side_effect=lambda *a: nullcontext((MagicMock(), 1))
                ) as services,
                patch.object(run.v, "Client"),
                patch.object(run.v, "check"),
                patch.object(run.v, "boundary"),
                patch.object(run.v, "Index", return_value=idx),
                patch.object(run, "ingest", return_value=(1, 23)) as loads,
                patch.object(run, "ready_index", return_value=[]) as ready,
                patch.object(run.measure, "memory", return_value={"Pss": 24}),
                patch.object(
                    run, "pool_for", side_effect=lambda *a: nullcontext(None)
                ) as pools,
                patch.object(run, "window", side_effect=window),
                patch.object(run, "stability") as stability,
                patch.object(run, "recovery") as recovery,
            ):
                stability.return_value = recovery.return_value = {}
                run.collect(
                    root,
                    {"mock": {"argv": [loader], "module_hashes": {}}},
                    inputs,
                    plan,
                    lambda key, fn: fn(),
                    out,
                    errors,
                )
            self.assertFalse(errors)
            self.assertEqual(
                (
                    loads.call_count,
                    ready.call_count,
                    services.call_count,
                    pools.call_count,
                ),
                (3, 3, 3, 9),
            )
            self.assertEqual((stability.call_count, recovery.call_count), (1, 1))
            job, record = json.loads(out.getvalue())
            self.assertEqual(job, "1-mock")
            self.assertEqual(len(record["extra_probes"]), 2)
            self.assertEqual([b["epoch"] for b in record["builds"]], [0, 1, 2])
            self.assertEqual(set(record["series"]), {"0", "1", "2", "3"})
            for series in record["series"].values():
                for clients in ("1", "2"):
                    rows = series[clients]["rounds"]
                    self.assertEqual(len(rows), 12)
                    self.assertTrue(all(len(r["order"]) == 3072 for r in rows))
                    self.assertEqual(series[clients]["controls"], [rows[2], rows[8]])

    def test_subset_requires_pinned_manifest(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "SUBSET.json").write_text("{}")
            self.assertIn("SUBSET.tsr", report.evidence_files(root))
            with self.assertRaisesRegex(ValueError, "unapproved subset"):
                report.verify(root, False)
            (root / "COMPLETE.json").touch()
            with self.assertRaisesRegex(ValueError, "ambiguous"):
                report.evidence_files(root)

    def test_split_evidence(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            payload = gzip.compress(bytes(range(256)))
            (root / report.RESULT).write_bytes(payload)
            for name in report.FILES:
                (root / name).write_bytes(b"fixture")
            parts = root / "parts"
            def check(folder):
                if (folder / report.RESULT).read_bytes() != payload:
                    raise ValueError("changed gzip")
            with patch.object(report, "verify", side_effect=check):
                report.publish_parts(root, parts, size=64)
                report.stage(parts, root / "joined")
                p = parts / (report.RESULT + ".part0001")
                p.write_bytes(b"changed")
                with self.assertRaisesRegex(ValueError, "changed gzip"):
                    report.stage(parts, root / "bad")
                p.unlink()
                with self.assertRaisesRegex(ValueError, "invalid result part"):
                    report.stage(parts, root / "missing")
                self.assertFalse((root / "bad").exists())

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

    def test_readback_separates_ann_misses_from_missing_vectors(self):
        from unittest.mock import MagicMock
        docs = [(1., 0.), (0., 1.)]
        for api in ("ft", "idx", "vsim"):
            idx = MagicMock(api=api, prefix="vb:")
            idx.decode.return_value = [1]
            with unittest.mock.patch.object(run, "index_count", return_value=2):
                idx.c.side_effect = [list(q) if api == "vsim" else vector.blob(q)
                                     for doc in docs for q in (doc, doc)]
                self.assertEqual(run.ready_index(idx, docs), [[0, 1, 0.], [1, 1, 1.]])
                idx.c.side_effect = [list(docs[1]) if api == "vsim" else vector.blob(docs[1])]
                with self.assertRaisesRegex(ValueError, "wrong vector"):
                    run.ready_index(idx, docs)

    def test_readiness_timeout_restored(self):
        from unittest.mock import MagicMock, patch
        idx = MagicMock()
        idx.c.sock.gettimeout.return_value = 60
        with patch.object(run, "index_count", side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):
                run.ready_index(idx, [(1., 0.)], 1800)
        calls = idx.c.sock.settimeout.call_args_list
        self.assertTrue(1790 < calls[0].args[0] <= 1800)
        self.assertEqual(calls[-1].args, (60,))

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
                    with run.pool_for(
                        port, 2, {0: [wire.pack(c) for c in commands]}
                    ) as pool:
                        result = run.window(
                            pool,
                            2,
                            idx,
                            0,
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
    def test_legacy_matrix(self):
        self.test_signed_matrix(legacy=True)

    @unittest.skipUnless(sys.platform == "linux", "offline OpenSSL")
    def test_signed_matrix(self, legacy=False):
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
            if not legacy:
                plan.update(
                    protocol="resp-vector-v3",
                    loader=dict(source="b" * 64, binary="c" * 64, pipeline=64),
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
            if not legacy:
                item["extra_probes"] = [probes, probes]
                item["build"]["acknowledged"] = plan["count"]
            item["builds"] = [dict(item["build"], epoch=i) for i in range(3)]
            filename = report.LEGACY if legacy else report.RESULT
            payload = (
                run.canonical(results)
                if legacy
                else run.canonical(["1-fixture", item]) + b"\n"
            )
            run.checkpoint.write(root / filename, gzip.compress(payload, mtime=0))
            run.signed(
                root,
                "COMPLETE",
                dict(
                    plan=digest(root / "plan.json"),
                    results=digest(root / filename),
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
                for f in ("plan.json", filename):
                    shutil.copyfile(root / f, folder / f)
                return report.verify(root, False)

            (src / "vector").mkdir()
            with patch.object(report, "stage", stub_stage):
                report.render(src, dst)
            html = (dst / "vectors.html").read_text()
            self.assertIn("Recall@10", html)
            self.assertIn("data-benchmark", html)
            payload = json.loads(html.split('<script type="application/json">')[1].split("</script>")[0])
            self.assertEqual(payload["rows"][0]["name"], "fixture")
            self.assertEqual(payload["resources"][0]["cpu"], 1)
            self.assertEqual(payload["rows"][0]["min_recall"], 1)
            self.assertEqual(payload["resources"][0]["avg_recall"], 1)
            self.assertEqual(len(payload["resources"][0]["blocks"]), 30)
            self.assertEqual(len((dst / "vectors.csv").read_text().splitlines()), 2)
            self.assertTrue((dst / "vectors.js").is_file())
            if not legacy:
                with patch.object(
                    report, "records", return_value=[("1-fixture", item)]
                ):
                    item["builds"][1]["acknowledged"] -= 1
                    with self.assertRaisesRegex(
                        ValueError, "incomplete build evidence"
                    ):
                        report.verify(root, False)
                    item["builds"][1]["acknowledged"] += 1
                    item["extra_probes"].pop()
                    with self.assertRaisesRegex(
                        ValueError, "incomplete build evidence"
                    ):
                        report.verify(root, False)
                with patch.object(report, "records", return_value=[]):
                    with self.assertRaisesRegex(ValueError, "missing jobs"):
                        report.verify(root, False)
            changed = record(1)
            changed["qps"] += 1
            with self.assertRaises(ValueError):
                report.audit_window(changed, plan, 1, 1)
            series["rounds"].pop()
            with self.assertRaises(ValueError):
                report.summary(series["rounds"], series["controls"])
            (root / filename).write_bytes(b"{}")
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
