"""Offline fixture. No database or public benchmark data."""

import os
import json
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
            if cmd == "PING":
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
                        wire.pack(value)
                        if isinstance(value, list)
                        else b":%d\r\n" % value
                    )
                except wire.ReplyError:
                    out = b"-ERR vector dimension\r\n"
            self.wfile.write(out)


class Checks(unittest.TestCase):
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
