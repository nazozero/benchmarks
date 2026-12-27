"""RESP vector checks and single-connection cosine retrieval measurements."""

import argparse
import hashlib
import itertools
import json
import math
import platform
import random
import secrets
import statistics
import struct
import sys
import time
from contextlib import closing
from pathlib import Path

from .wire import Client, ReplyError, eq


class Silent:
    def event(self, *_):
        pass


def blob(v):
    return struct.pack(f"<{len(v)}f", *v)


def unit(v):
    length = math.hypot(*v)
    return tuple(x / length for x in v)


def corpus(seed, count, dim):
    rng = random.Random(seed)
    for _ in range(count):
        v = unit([rng.gauss(0, 1) for _ in range(dim)])
        yield struct.unpack(f"<{dim}f", blob(v))


def truth(data, queries, k):
    docs = list(map(unit, data))

    def nearest(query):
        q = unit(query)
        scores = [math.fsum(a * b for a, b in zip(q, v)) for v in docs]
        return sorted(range(len(scores)), key=scores.__getitem__, reverse=True)[:k]

    return [nearest(q) for q in queries]


class Index:
    def __init__(self, client, api, dim, *, audit=False):
        self.values = {} if audit else None
        self.c, self.api = client, api
        self.name = "vb" + secrets.token_hex(10)
        self.prefix = self.name + ":"
        self.keys = {}
        self.metric = ()
        if api=="vsim":
            try:
                description=client("COMMAND","INFO","XVCREATE")
            except ReplyError:
                description=None
            if isinstance(description,list) and description and description[0]:
                # Extended Vector Sets default to L2. Request cosine on every write.
                self.metric=("XDISTANCE_METRIC","COSINE")
        if api == "ft":
            eq(
                client(
                    "FT.CREATE",
                    self.name,
                    "ON",
                    "HASH",
                    "PREFIX",
                    1,
                    self.prefix,
                    "SCHEMA",
                    "v",
                    "VECTOR",
                    "HNSW",
                    6,
                    "TYPE",
                    "FLOAT32",
                    "DIM",
                    dim,
                    "DISTANCE_METRIC",
                    "COSINE",
                ),
                b"OK",
            )
        elif api == "idx":
            client(
                "IDX.CREATE",
                self.name,
                "ON",
                "PREFIX",
                self.prefix,
                "FIELD",
                "v",
                "TYPE",
                "vector",
                "KIND",
                "ann",
                "DIM",
                dim,
                "DISTANCE",
                "cosine",
            )

    def put(self, i, v):
        key = (self.prefix + str(i)).encode()
        old = key in self.keys
        self.keys[key] = i
        if self.api == "vsim":
            result = self.c("VADD", self.name, "FP32", blob(v), key, "NOQUANT", *self.metric)
        else:
            result = self.c("HSET", key, "v", blob(v))
        eq(result, int(not old))
        if self.values is not None:
            self.values[i] = tuple(v)

    def remove(self, i):
        key = (self.prefix + str(i)).encode()
        eq(
            self.c("VREM", self.name, key)
            if self.api == "vsim"
            else self.c("DEL", key),
            1,
        )
        del self.keys[key]
        if self.values is not None:
            del self.values[i]

    def contents(self, deleted=()):
        """Read back the source independently of the KNN ranking."""
        if self.api == "vsim":
            eq(self.c("VCARD", self.name), len(self.values))
        for i in [*self.values, *deleted]:
            key = (self.prefix + str(i)).encode()
            if self.api == "vsim":
                actual = self.c("VEMB", self.name, key)
                if i in deleted:
                    eq(actual, [] if self.metric else None)
                else:
                    # Vector sets may return normalized values.
                    got = unit(tuple(map(float, actual)))
                    for a,b in zip(got, unit(self.values[i]), strict=True):
                        if not math.isclose(a,b,abs_tol=1e-5):
                            raise AssertionError(f"wrong vector component at {i}")
            else:
                eq(self.c("HGET", key, "v"), None if i in deleted else blob(self.values[i]))

    def query(self, v, k, ef=None):
        extra = ("EF", ef) if ef else ()
        if self.api == "vsim":
            return ("VSIM", self.name, "FP32", blob(v), "COUNT", k, *extra)
        if self.api == "idx":
            return ("IDX.QUERY", self.name, "KNN", blob(v), "LIMIT", k, *extra)
        return (
            "FT.SEARCH",
            self.name,
            f"*=>[KNN {k} @v $q"
            + (f" EF_RUNTIME {ef}" if ef else "")
            + " AS distance]",
            "NOCONTENT",
            "SORTBY",
            "distance",
            "ASC",
            "LIMIT",
            0,
            k,
            "PARAMS",
            2,
            "q",
            blob(v),
            "DIALECT",
            2,
        )

    def decode(self, reply, k, query=None):
        if not isinstance(reply, list):
            raise TypeError("invalid KNN response")
        if self.api == "ft":
            if not reply or type(reply[0]) is not int or reply[0] < k:
                raise ValueError("incomplete FT result")
            reply = reply[1:]
        if self.api == "idx":
            pairs = (
                reply
                if all(isinstance(x, list) for x in reply)
                else list(zip(reply[::2], reply[1::2], strict=True))
            )
            distances = [float(distance) for key, distance in pairs]
            if not all(math.isfinite(x) for x in distances) or distances != sorted(
                distances
            ):
                raise ValueError("invalid or unsorted distances")
            if self.values is not None and query is not None:
                for (key, _), d in zip(pairs, distances, strict=True):
                    doc = self.values[self.keys[key]]
                    want = 1 - math.fsum(a*b for a,b in zip(unit(query),unit(doc),strict=True))
                    # IDX.QUERY serializes cosine distances with four decimals.
                    if not math.isclose(d,want,abs_tol=5.1e-5):
                        raise AssertionError(f"cosine distance {d} != {want}")
            reply = [key for key, distance in pairs]
        if (
            len(reply) != k
            or any(x not in self.keys for x in reply)
            or len(set(reply)) != k
        ):
            raise ValueError("missing, duplicate or unknown neighbor")
        return [self.keys[x] for x in reply]

    def expect(self, v, expected):
        eq(self.decode(self.c(*self.query(v, len(expected))), len(expected), v), expected)

    def wait(self, v, expected):
        end = time.monotonic() + 5
        while True:
            try:
                response = self.c(*self.query(v, len(expected)))
            except ReplyError as error:
                if not str(error).startswith("INDEXBUILDING ") or time.monotonic() >= end:
                    raise
                time.sleep(0.025)
                continue
            try:
                if self.decode(response, len(expected), v) == expected:
                    return
            except ValueError:
                pass
            if time.monotonic() >= end:
                raise AssertionError(
                    f"{self.api}: expected {expected}, received {response!r}"
                )
            time.sleep(0.025)

    def close(self):
        if self.api == "vsim":
            self.c("DEL", self.name)
        else:
            self.c("FT.DROPINDEX" if self.api == "ft" else "IDX.DROP", self.name)
            keys = list(self.keys)
            for i in range(0, len(keys), 128):
                self.c("DEL", *keys[i : i + 128])


def recovered(idx):
    idx.contents([3])
    idx.wait((1, 0, 0, 0), [1, 2, 4, 5, 6, 7, 0])
    idx.expect((-1, 0, 0, 0), [0])
    idx.expect((5, 3, 0, 0), [2, 4, 1, 5, 6, 7, 0])
    idx.put(3, (1, 0, 0, 0))
    idx.wait((1, 0, 0, 0), [3])
    idx.contents()


def boundary(client, api):
    """Exercise cardinality edges, ties and repeated mutations without restarting."""
    with closing(Index(client, api, 4, audit=True)) as index:
        q = (1, 0, 0, 0)
        index.put(0, q)
        index.wait(q, [0])
        for step in range(16):
            index.put(1, (2, 0, 0, 0))
            deadline = time.monotonic() + 5
            while True:
                reply = client(*index.query(q, 2))
                try:
                    eq(sorted(index.decode(reply, 2, q)), [0, 1])
                    break
                except ValueError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.025)
            index.put(1, (-1, 0, 0, 0))
            index.wait((-1, 0, 0, 0), [1])
            index.remove(1)
            index.wait(q, [0])
            eq(client("PING"), b"PONG")
        index.contents([1])
        index.put(2, (0, 1, 0, 0))
        index.wait(q, [0, 2])
        # K can exceed the population. Never pad, duplicate or return a deleted id.
        eq(index.decode(client(*index.query(q, 3)), 2, q), [0, 2])
        for dim in (1, 3, 5, 8):
            try:
                client(*index.query((1,) * dim, 1))
            except ReplyError as e:
                if not (api == "idx" and ": bad arguments" in str(e)) and not any(
                    x in str(e).lower()
                    for x in ("dim", "size", "length", "vector", "float", "blob")
                ):
                    raise
            else:
                raise AssertionError("invalid query dimension accepted")
            index.expect(q, [0, 2])


def check(client, api):
    with closing(Index(client, api, 4, audit=True)) as index:
        for i, v in enumerate(
            [(1, 0, 0, 0), (3, 4, 0, 0), (0, 1, 0, 0), (-1, 0, 0, 0)]
        ):
            index.put(i, v)
        q = (1, 0, 0, 0)
        index.wait(q, [0, 1, 2])
        index.expect((0, 1, 0, 0), [2, 1])
        index.expect((10, 0, 0, 0), [0, 1, 2, 3])
        index.expect((-1, 0, 0, 0), [3])
        # A dimension error must neither succeed nor damage the index.
        try:
            client(*index.query((1, 0, 0), 1))
        except ReplyError as exc:
            if not (api == "idx" and ": bad arguments" in str(exc)) and not any(
                x in str(exc).lower()
                for x in ("dim", "size", "length", "vector", "float", "blob")
            ):
                raise
        else:
            raise AssertionError("wrong dimension accepted")
        index.expect(q, [0, 1, 2, 3])
        index.put(0, (-4, 3, 0, 0))
        index.wait(q, [1, 2, 0])
        index.remove(1)
        index.wait(q, [2, 0, 3])
        index.put(1, (5, 1, 0, 0))
        index.wait(q, [1, 2, 0, 3])
        index.expect((0, 1, 0, 0), [2, 0, 1])
        index.contents()


def assess(data, queries, expected, hits):
    recalls = []
    for q, want, actual in zip(queries, expected, hits, strict=True):
        if (
            any(type(i) is not int or not 0 <= i < len(data) for i in actual)
            or len(actual) != len(want)
            or len(set(actual)) != len(actual)
        ):
            raise ValueError("invalid result cardinality")
        query = unit(q)
        scores = [
            math.fsum(a * b for a, b in zip(query, unit(data[i]))) for i in actual
        ]
        if any(a + 1e-5 < b for a, b in itertools.pairwise(scores)):
            raise ValueError("neighbors out of cosine order")
        recalls.append(len(set(actual) & set(want)) / len(want))
    return statistics.mean(recalls)


def benchmark(client, api, args):
    vectors = list(corpus(args.seed, args.count + args.queries, args.dim))
    data, queries = vectors[: args.count], vectors[args.count :]
    expected = truth(data, queries, args.k)
    result = {
        "api": api,
        "metric": "cosine",
        "seed": args.seed,
        "count": args.count,
        "protocol": "vector-p1-v1",
        "connections": 1,
        "pipeline": 1,
        "timer": "perf_counter_ns",
        "python": sys.version,
        "cpu": platform.machine(),
        "driver_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "target_recall": args.recall,
        "dim": args.dim,
        "k": args.k,
        "queries": args.queries,
        "round_count": args.rounds,
        "corpus_sha256": hashlib.sha256(b"".join(map(blob, vectors))).hexdigest(),
        "expected": expected,
        "rounds": [],
    }
    with closing(Index(client, api, args.dim)) as idx:
        start = time.perf_counter_ns()
        for i, v in enumerate(data):
            idx.put(i, v)
        result["load_ns"] = time.perf_counter_ns() - start
        # Verify visibility across the entire corpus, outside timed queries.
        for i, v in enumerate(data):
            idx.wait(v, [i])
        result["load_and_verify_ns"] = time.perf_counter_ns() - start
        commands = [idx.query(v, args.k) for v in queries]
        for cmd in commands:
            idx.decode(client(*cmd), args.k)
        rng = random.Random(args.seed)
        for _ in range(args.rounds):
            order = list(range(len(commands)))
            rng.shuffle(order)
            batch = [commands[i] for i in order]
            times, replies = [], []
            start = time.perf_counter_ns()
            for cmd in batch:
                t = time.perf_counter_ns()
                replies.append(client(*cmd))
                times.append(time.perf_counter_ns() - t)
            elapsed = time.perf_counter_ns() - start
            hits = [idx.decode(r, args.k) for r in replies]
            result["rounds"].append(
                {
                    "elapsed_ns": elapsed,
                    "latency_ns": times,
                    "query_order": order,
                    "hits": hits,
                }
            )
    return score(result, data, queries, expected)


def score(result, data, queries, expected):
    rng = random.Random(result["seed"])
    n = len(queries)
    if not result["rounds"] or len(result["rounds"]) != result["round_count"]:
        raise ValueError("missing rounds")
    for r in result["rounds"]:
        order = list(range(n))
        rng.shuffle(order)
        eq(r["query_order"], order)
        times = sorted(r["latency_ns"])
        if (
            len(times) != n
            or any(type(t) is not int or t <= 0 for t in times)
            or type(r["elapsed_ns"]) is not int
            or sum(times) > r["elapsed_ns"]
        ):
            raise ValueError("invalid timings")
        r["recall"] = assess(
            data, [queries[i] for i in order], [expected[i] for i in order], r["hits"]
        )
        r["qps"] = n * 1e9 / r["elapsed_ns"]
        r["p50_us"] = statistics.median(times) / 1000
        for q in (95, 99):
            r[f"p{q}_us"] = times[math.ceil(q * n / 100) - 1] / 1000
    if not 0 < result["load_ns"] <= result["load_and_verify_ns"]:
        raise ValueError("invalid load interval")
    result["insert_per_s"] = len(data) * 1e9 / result["load_ns"]
    result["median"] = {
        k: statistics.median(r[k] for r in result["rounds"])
        for k in ("qps", "recall", "p50_us", "p95_us", "p99_us")
    }
    result["meets_recall"] = all(
        r["recall"] >= result["target_recall"] for r in result["rounds"]
    )
    qps = [r["qps"] for r in result["rounds"]]
    result["qps_cv_pct"] = 100 * statistics.pstdev(qps) / statistics.mean(qps)
    return result


def replay(records):
    reference = None
    for r in records:
        settings = {
            k: r[k]
            for k in (
                "seed",
                "dim",
                "count",
                "queries",
                "k",
                "round_count",
                "target_recall",
                "driver_sha256",
                "cpu",
                "python",
            )
        }
        if (
            not 0 < r["target_recall"] <= 1
            or not 1 <= r["k"] <= r["count"]
            or r["queries"] < 1
            or r["dim"] < 2
        ):
            raise ValueError("invalid workload")
        if reference is not None and settings != reference:
            raise ValueError("incompatible vector protocols")
        if reference is None:
            reference = settings
            vectors = list(corpus(r["seed"], r["count"] + r["queries"], r["dim"]))
            data, queries = vectors[: r["count"]], vectors[r["count"] :]
            expected = truth(data, queries, r["k"])
            sha = hashlib.sha256(b"".join(map(blob, vectors))).hexdigest()
        eq(
            [r[k] for k in ("metric", "protocol", "pipeline", "connections", "timer")],
            ["cosine", "vector-p1-v1", 1, 1, "perf_counter_ns"],
        )
        eq(r["corpus_sha256"], sha)
        eq(r["expected"], expected)
        original = json.dumps(r, sort_keys=True, allow_nan=False)
        score(r, data, queries, expected)
        eq(json.dumps(r, sort_keys=True, allow_nan=False) == original, True)
        eq(r["status"], "passed" if r["meets_recall"] else "below_recall")
    if reference is None:
        raise ValueError("no measurements")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    if sys.argv[1:2] == ["review"]:
        p.add_argument("review")
        p.add_argument("inputs", nargs="+", type=Path)
        rows = []
        for path in p.parse_args().inputs:
            batch = json.loads(path.read_bytes())
            measured = [v for v in batch.values() if v["status"] != "unsupported"]
            if not measured or any("rounds" not in v for v in measured):
                p.error(f"{path}: missing or failed measurement")
            rows.extend((path, r) for r in measured)
        replay([r for _, r in rows])
        for path, r in rows:
            print(path, r["api"], r["status"], r["median"])
        return
    p.add_argument("action", choices=["check", "bench"])
    p.add_argument("output", type=Path)
    p.add_argument("--port", type=int, default=6379)
    p.add_argument("--api", choices=["all", "vsim", "ft", "idx"], default="all")
    for name, default in {
        "count": 1000,
        "queries": 100,
        "dim": 128,
        "k": 10,
        "rounds": 12,
        "seed": 2026,
    }.items():
        p.add_argument("--" + name, type=int, default=default)
    p.add_argument("--recall", type=float, default=0.95)
    a = p.parse_args()
    if not 0 < a.recall <= 1:
        p.error("require 0 < recall <= 1")
    if not (1 <= a.k <= a.count and a.queries > 0 and a.dim >= 2 and a.rounds > 0):
        p.error("require 1 <= k <= count, dim >= 2 and positive queries and rounds")
    reports = {}
    with a.output.open("x", encoding="utf8") as out:
        for api in ["vsim", "ft", "idx"] if a.api == "all" else [a.api]:
            try:
                with closing(Client(a.port, "vector", Silent(), 30)) as client:
                    check(client, api)
                    boundary(client, api)
                    record = benchmark(client, api, a) if a.action == "bench" else {}
                    reports[api] = dict(
                        status="passed"
                        if record.get("meets_recall", True)
                        else "below_recall",
                        **record,
                    )
            except (
                ReplyError,
                AssertionError,
                ValueError,
                OSError,
                EOFError,
                TypeError,
            ) as exc:
                absent = (
                    isinstance(exc, ReplyError)
                    and "unknown command" in str(exc).lower()
                    and getattr(exc, "request", None)
                    in ("VADD", "FT.CREATE", "IDX.CREATE")
                )
                reports[api] = {
                    "status": "unsupported" if absent else "failed",
                    "error": str(exc),
                }
            print(
                api,
                reports[api]["status"],
                reports[api].get("median", reports[api].get("error", "")),
            )
        json.dump(reports, out, allow_nan=False)
    if not any(r["status"] == "passed" for r in reports.values()) or any(
        r["status"] in ("failed", "below_recall") for r in reports.values()
    ):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
