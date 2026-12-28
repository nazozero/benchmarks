"""Offline high-recall fixture tests. No dataset downloads or database binaries."""

import socketserver
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import vector_high as high
from correctness import wire
from vector_high import vr


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        while True:
            try:
                if not wire.read(self.rfile):
                    return
            except (EOFError, ConnectionError):
                return
            self.wfile.write(wire.pack([str(i) for i in range(10)]))


class Checks(unittest.TestCase):
    def test_calibration(self):
        self.assertEqual(set(vr.DEFAULT_SERVICES), {"kividb", "kevy", "redis", "dragonfly", "nazo"})
        seen = []

        def probe(ef):
            self.assertNotIn(ef, seen)
            seen.append(ef)
            if ef and ef > 1024:
                return None
            width = ef or 10
            return {"recall": min(0.998, 0.9 + width / 10000), "qps": 1 / width, "p99_us": width}

        self.assertEqual(high.search(probe), [512, 1024])
        self.assertEqual(high.search(lambda ef: {"recall": 1, "qps": 1, "p99_us": 1}), [None])
        self.assertRaises(ValueError, high.search, lambda ef: None)

    def test_rounds(self):
        groups = [list(high.schedule(e)) for e in range(3)]
        self.assertEqual([len(g) for g in groups], [5, 4, 5])
        self.assertEqual([s for g in groups for s, _, aa in g if aa], [2, 8])
        for g in groups:
            for i, (_, order, aa) in enumerate(g):
                self.assertEqual(sorted(order), list(range(1000, 10000)))
                if aa:
                    self.assertEqual(g[i - 1][1], order)

        def sample(qps, recall):
            return {
                "qps": qps,
                "recall": recall,
                "p50_us": 1,
                "p95_us": 2,
                "p99_us": 3,
                "client_busy": 10,
                "server_cores": 1,
                "pss_kib": 1024,
            }

        epochs = [
            {
                key: [sample(9999 if aa else rate, quality) for _, _, aa in g]
                for key, rate, quality in [("64", 100, 0.997), ("128", 60, 0.999)]
            }
            for g in groups
        ]
        epochs[2]["128"][0]["recall"] = 0.99899
        results = high.summarize("test", epochs)["targets"]
        self.assertEqual([r["met"] for r in results], [True, True, False])
        self.assertEqual(results[1]["qps"][0], 100)
        self.assertEqual(results[2]["ef"], "128")

    def test_full_holdout_floor(self):
        plan = {**high.POLICY, "expected": [list(range(10))] * 10000, "ties": {}, "count": 1183514}
        seed, order, _ = next(high.schedule(0))
        n = 12
        ns = 3_000_000_000
        row = {
            "cycles": [1] * n,
            "workers": [[0, ns, 0]] * n,
            "query_order": [x for i in range(n) for x in order[i::n]],
            "hits": [list(range(10))] * 9000,
            "latency_ns": [1000] * 9000,
            "elapsed_ns": ns,
            "server_cpu_ns": ns,
            "server_cores": 1,
            "p50_us": 1,
            "p95_us": 1,
            "p99_us": 1,
            "qps": 3000,
            "client_busy": 0,
            "limited": False,
            "recall": 1,
            "pss_kib": 1,
        }
        high.report.audit_window(row, plan, n, seed)
        row["elapsed_ns"] -= 1
        self.assertRaisesRegex(
            ValueError, "shared pass", high.report.audit_window, row, plan, n, seed
        )
        row["elapsed_ns"] = ns
        row["query_order"][0] = 999
        self.assertRaisesRegex(
            ValueError, "query order", high.report.audit_window, row, plan, n, seed
        )

    def test_shared_pass_and_replay(self):
        import numpy as np

        docs = np.eye(10, dtype="<f4")
        queries = np.ones((17, 10), dtype="<f4")
        inputs = vr.ground_truth(docs, queries, len(queries), 10)
        idx = SimpleNamespace(
            api="vsim",
            query=lambda *args: ("TEST",),
            c=lambda *args: list(range(10)),
            decode=lambda row, k: [int(x) for x in row],
        )
        plan = {
            "expected": inputs[2],
            "ties": inputs[3],
            "count": 10,
            "clients": [2],
            "calibration": 4,
            "query_count": 17,
            "repeats": 1,
            "partition": True,
            "min_ns": 1000000,
            "min_queries": 13,
        }
        with socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with (
                    patch.object(vr.measure, "memory", return_value={"Pss": 1024}),
                    patch.object(vr.measure, "cpu", return_value=0),
                    patch.object(high, "TOTAL", 17),
                    patch.object(high, "CAL", 4),
                    patch.dict(high.POLICY, min_ns=1000000, min_queries=13),
                ):
                    first = None
                    for epoch in range(3):
                        value = high.run_index(
                            idx,
                            SimpleNamespace(pid=1),
                            server.server_address[1],
                            inputs,
                            2,
                            epoch,
                            first,
                        )
                        value.update(
                            epoch=epoch,
                            visibility=[[i, i, 1.0] for i in range(10)],
                            ready_ns=2,
                            insert_ns=1,
                            peak_kib=1,
                        )
                        high.audit(inputs, plan, value, epoch, first)
                        first = first or value
                    row = value["series"]["default"][0]
                    row["cycles"][0] += 1
                    self.assertRaises(ValueError, high.audit, inputs, plan, value, epoch, first)
                    row["cycles"][0] -= 1
                    row["recall"] = 0.99
                    self.assertRaises(ValueError, high.audit, inputs, plan, value, epoch, first)
            finally:
                server.shutdown()
                thread.join()

    def test_checkpoint_resume_and_seal(self):
        import hashlib
        import tempfile
        import time
        from contextlib import ExitStack
        from pathlib import Path

        with tempfile.TemporaryDirectory() as folder, ExitStack() as stack:
            root = Path(folder)
            source = root / "fixture"
            source.write_bytes(b"offline")
            (root / "signer.pem").write_bytes(b"fixture")
            (root / "resume.pem").write_bytes(b"fixture")

            class Train:
                shape = (1183514, 100)

                def __len__(self):
                    return 1183514

            inputs = (Train(), None, [[0] * 10] * high.TOTAL, {})
            services = {"test": {}}

            def freeze(*args):
                return {
                    "servers": services,
                    "environment": {"server": [0], "client": [1]},
                    "clients": [1],
                    "signer": high.digest(root / "signer.pem"),
                    "formal": True,
                    "dataset": high.digest(source),
                    "count": 1183514,
                    "dim": 100,
                    "k": 10,
                    "metric": "cosine",
                    "loader": {"pipeline": 64},
                    "expected": inputs[2],
                    "ties": {},
                }

            def sign(file, private, formal):
                file.with_suffix(".sig").write_bytes(hashlib.sha256(file.read_bytes()).digest())
                file.with_suffix(".tsr").touch()
                return "verified"

            def verify(file):
                high.require(
                    file.with_suffix(".sig").read_bytes()
                    == hashlib.sha256(file.read_bytes()).digest(),
                    "changed",
                )

            def audit(inputs, plan, value, epoch, first):
                return {
                    "64": [
                        {
                            "qps": 100.0,
                            "recall": 0.99,
                            "p50_us": 1,
                            "p95_us": 2,
                            "p99_us": 3,
                            "client_busy": 10,
                            "server_cores": 1,
                            "pss_kib": 1024,
                        }
                        for _ in high.schedule(epoch)
                    ]
                }

            stamp = int(time.time())
            for obj, key, fn in [
                (high.extra, "GLOVE", high.digest(source)),
                (vr, "dataset", lambda *_: inputs),
                (vr, "freeze", freeze),
                (high, "audit", audit),
                (high.attest, "sign", sign),
                (high.attest, "verify_local", verify),
                (
                    high.attest,
                    "verify_time",
                    lambda p: stamp if p.name == "plan.json" else int(time.time()),
                ),
                (
                    high.attest,
                    "openssl",
                    lambda *a, **kw: hashlib.sha256(a[-1].read_bytes()).digest(),
                ),
                (high.os, "sched_setaffinity", lambda *_: None),
            ]:
                stack.enter_context(patch.object(obj, key, fn, create=True))
            stack.enter_context(patch.object(high.traceback, "print_exc"))
            good = {"api": "ft", "chosen": [64]}
            with patch.object(high, "build", side_effect=[good, ValueError(), ValueError()]):
                self.assertRaisesRegex(
                    ValueError, "incomplete builds", high.campaign, root, source, services
                )
            self.assertFalse((root / "COMPLETE.json").exists())
            with patch.object(high, "build", return_value=good) as build:
                results = high.campaign(root, source, services)
                self.assertEqual([c.args[-2] for c in build.call_args_list], [1, 2])
                self.assertEqual(high.campaign(root, source), results)
                self.assertEqual(len((root / "targets.csv").read_text().splitlines()), 4)
                (root / "test-build-1.json").write_bytes(b"tampered")
                self.assertRaisesRegex(ValueError, "changed", high.campaign, root, source)
