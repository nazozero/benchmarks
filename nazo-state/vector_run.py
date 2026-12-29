"""Linux vector track. Only run starts services. No shared keyspace or supplied ports."""

import argparse
import gzip
import hashlib
import json
import math
import multiprocessing as mp
import os
import random
import socket
import subprocess
import tempfile
import time
from concurrent.futures import ProcessPoolExecutor
from contextlib import closing, contextmanager
from pathlib import Path
from urllib.request import urlopen

import attest
import auto
import bench
import checkpoint
import fleet
import hardware
import increments
import measure
import two_hour
from correctness import vector as v
from correctness.wire import pack
from correctness.features import verify_files, verify_loaded
from measure import require
from suite import canonical, digest
from vector_report import (
    CANDIDATES,
    CONTROLS,
    choose,
    credit,
    recall_at_k,
    verify,
    records,
    RESULT,
)

SOURCE = "https://ann-benchmarks.com/glove-100-angular.hdf5"


def dataset(path, n=512, k=10):
    import h5py
    import numpy as np

    with h5py.File(path, "r") as f:
        require(f.attrs["distance"] in ("angular", b"angular"), "angular data required")
        train = np.asarray(f["train"], dtype="<f4")
        query = np.asarray(f["test"][:n], dtype="<f4")
    return ground_truth(train, query, n, k)


def ground_truth(train, query, n, k):
    import numpy as np

    require(
        len(query) == n
        and train.ndim == query.ndim == 2
        and train.shape[1] == query.shape[1]
        and len(train) >= k,
        "invalid dimensions",
    )
    for a in (train, query):
        require(
            np.isfinite(a).all() and (np.linalg.norm(a, axis=1) > 0).all(),
            "invalid vectors",
        )
    # Exhaustive cosine over exactly the FP32 inputs on the wire.
    q = query.astype("float64")
    q /= np.linalg.norm(q, axis=1)[:, None]
    scores = np.empty((n, 0))
    ids = np.empty((n, 0), dtype="int64")
    for i in range(0, len(train), 4096):
        block = train[i : i + 4096].astype("float64")
        block /= np.linalg.norm(block, axis=1)[:, None]
        values = np.column_stack((scores, q @ block.T))
        candidates = np.column_stack(
            (ids, np.broadcast_to(np.arange(i, i + len(block)), (n, len(block))))
        )
        top = np.argsort(-values, axis=1, kind="stable")[:, : k + 1]
        scores = np.take_along_axis(values, top, axis=1)
        ids = np.take_along_axis(candidates, top, axis=1)
    ties = {}
    if len(train) > k:
        for i in np.flatnonzero(abs(scores[:, k - 1] - scores[:, k]) <= 1e-12):
            threshold = scores[i, k - 1]
            strict = int(np.sum(scores[i, :k] > threshold + 1e-12))
            equal = []
            for j in range(0, len(train), 4096):
                block = train[j : j + 4096].astype("float64")
                block /= np.linalg.norm(block, axis=1)[:, None]
                equal.extend(
                    (
                        j + np.flatnonzero(abs(block @ q[i] - threshold) <= 1e-12)
                    ).tolist()
                )
            ties[str(i)] = [strict, equal]
    return train, query, ids[:, :k].tolist(), ties


@contextmanager
def service(engine, cores, folder, crash=False):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    argv = [s.format(port=port, cores=len(cores), dir=folder) for s in engine["argv"]]
    with (folder / "server.log").open("ab") as log:
        proc = measure.launch(argv, cores, folder, log)
        try:
            end = time.monotonic() + 60
            while True:
                require(proc.poll() is None, "unexpected server exit")
                try:
                    with closing(v.Client(port, "ping", v.Silent(), 2)) as c:
                        if c("PING") == b"PONG":
                            break
                except OSError:
                    pass
                require(time.monotonic() < end, "startup timeout")
                time.sleep(0.05)
            measure.check_owner(proc, port, cores)
            verify_loaded(proc.pid, engine["module_hashes"])
            yield proc, port
            if crash:
                return
            require(proc.poll() is None, "server exited")
            measure.check_owner(proc, port, cores)
        finally:
            measure.stop(proc)


def build_loader(root):
    source = Path(__file__).with_name("vector_load.rs")
    binary = root / "vector-load"
    subprocess.run(
        [
            os.environ.get("RESP_VECTOR_RUSTC", "rustc"),
            "--edition=2021",
            "-O",
            source.name,
            "-o",
            binary.resolve(),
        ],
        cwd=source.parent,
        check=True,
    )
    return dict(source=digest(source), binary=digest(binary), pipeline=64)


def ingest(binary, index, port, train, proc):
    """One ordered connection, with every insert acknowledged before readiness."""
    import numpy as np

    require(
        train.flags.c_contiguous and train.dtype == np.dtype("<f4"),
        "invalid FP32 layout",
    )
    rows, dim = train.shape
    api = "xvsim" if index.metric else index.api
    require(not index.keys and index.values is None, "expected a fresh load index")
    # Generate the expected namespace once, outside the insertion timer.
    index.keys = {(index.prefix + str(i)).encode(): i for i in range(rows)}
    args = [binary, str(port), api, index.name, str(rows), str(dim * 4)]
    peak = measure.memory(proc.pid)["Pss"]
    start = time.perf_counter_ns()
    with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
        try:
            for first in range(0, rows, 4096):
                end = min(first + 4096, rows)
                child.stdin.write(memoryview(train[first:end]).cast("B"))
                child.stdin.flush()
                require(
                    child.stdout.readline() == f"{end}\n".encode(),
                    "incomplete insert batch",
                )
                peak = max(peak, measure.memory(proc.pid)["Pss"])
            child.stdin.close()
            require(
                child.wait(timeout=65) == 0 and not child.stdout.read(),
                "failed insert validation",
            )
        finally:
            if child.poll() is None:
                child.kill()
    return start, peak


def validate_neighbors(train, queries, truth, indices, hits, ties):
    """Check every ID and cosine ordering in bounded blocks for live and replay."""
    import numpy as np

    require(len(hits) == len(indices) > 0, "missing queries")
    k = len(truth[0])
    require(
        k > 0 and all(type(i) is int and 0 <= i < len(queries) for i in indices),
        "invalid query ID",
    )
    require(
        all(
            len(row) == k and all(type(i) is int and 0 <= i < len(train) for i in row)
            for row in hits
        ),
        "invalid neighbor IDs",
    )
    # Repeat identical cosine checks once, but weight every observed response.
    original = indices, hits
    if len(hits) > 1024:
        pairs = dict.fromkeys((i, tuple(h)) for i,h in zip(indices,hits,strict=True))
        indices, hits = map(list, zip(*pairs))
    data, q = np.asarray(train), np.asarray(queries)
    batch = max(1, min(512, (8 << 20) // (k * data.shape[1] * 8)))
    for start in range(0, len(hits), batch):
        ids = np.asarray(hits[start : start + batch], dtype=np.intp)
        require(
            not np.any(np.diff(np.sort(ids, axis=1), axis=1) == 0), "duplicate neighbor"
        )
        vectors = data[ids].astype(np.float64, copy=False)
        query = q[indices[start : start + batch]].astype(np.float64, copy=False)
        with np.errstate(invalid="ignore", divide="ignore"):
            scores = np.einsum("bkd,bd->bk", vectors, query)
            scores /= np.sqrt(np.einsum("bkd,bkd->bk", vectors, vectors))
            scores /= np.sqrt(np.einsum("bd,bd->b", query, query))[:, None]
        require(np.isfinite(scores).all(), "invalid cosine")
        require(
            not (scores[:, :-1] + 1e-5 < scores[:, 1:]).any(),
            "neighbors out of cosine order",
        )
    return recall_at_k(truth, *original, ties)


def worker_init(port, gate, requests, done=None):
    global connection, barrier, frames, stop_pass
    stop_pass = done
    connection = v.Client(port, "load", v.Silent(), 30)
    barrier, frames = gate, requests


def worker(candidate, indices, limits=None):
    requests = frames[candidate]
    barrier.wait(timeout=60)
    start = time.perf_counter_ns()
    cpu = time.process_time_ns()
    samples = []
    while True:
        for i in indices:
            frame = requests[i]
            t = time.perf_counter_ns()
            connection.sock.sendall(frame)
            reply = connection.recv()
            samples.append((time.perf_counter_ns() - t, reply))
        if limits and stop_pass is not None:
            # Only the dedicated high-recall track partitions a complete pass.
            # Every client must finish the same number of passes before stopping.
            if barrier.wait(timeout=600) == 0:
                stop_pass.value = time.perf_counter_ns() - start >= limits[0]
            barrier.wait(timeout=600)
            if stop_pass.value:
                break
            continue
        if not limits or (len(samples) >= limits[1] and time.perf_counter_ns()-start >= limits[0]):
            break
    return start, time.perf_counter_ns(), time.process_time_ns() - cpu, samples


def window(pool, clients, index, candidate, order, train, q, truth, proc, ties=None, limits=None, *, partition=False):
    cpu = measure.cpu(proc.pid)
    groups = [order[i::clients] for i in range(clients)]
    if limits and not partition:
        groups = [order[i:]+order[:i] for i in range(clients)]
        limits = limits[0], math.ceil(limits[1]/clients)
    tasks = [pool.submit(worker, candidate, g, limits) for g in groups]
    results = [t.result(timeout=660 if partition else 120) for t in tasks]
    cpu = measure.cpu(proc.pid) - cpu
    elapsed = max(r[1] for r in results) - min(r[0] for r in results)
    timings = []
    hits = []
    indices = []
    for g, (_, _, _, samples) in zip(groups, results, strict=True):
        if limits:
            g = g * (len(samples)//len(g))
        for i, (ns, reply) in zip(g, samples, strict=True):
            timings.append(ns)
            indices.append(i)
            hits.append(index.decode(reply, len(truth[i])))
    recall = validate_neighbors(train, q, truth, indices, hits, ties or {})
    busy = max(100 * c / (b - a) for a, b, c, _ in results)
    times = sorted(timings)
    return dict(
        qps=len(times) * 1e9 / elapsed,
        recall=recall,
        client_busy=busy,
        limited=busy > 95,
        server_cores=cpu / elapsed,
        server_cpu_ns=cpu,
        workers=[list(r[:3]) for r in results],
        **({"cycles":[len(r[3])//len(g) for r,g in zip(results,groups)]} if limits else {}),
        pss_kib=measure.memory(proc.pid)["Pss"],
        elapsed_ns=elapsed,
        query_order=indices,
        hits=hits,
        latency_ns=timings,
        **{
            f"p{x}_us": times[math.ceil(x * len(times) / 100) - 1] / 1000
            for x in (50, 95, 99)
        },
    )


def pool_for(port, clients, requests, *, partition=False):
    ctx = mp.get_context("spawn")
    return ProcessPoolExecutor(
        clients,
        mp_context=ctx,
        initializer=worker_init,
        initargs=(port, ctx.Barrier(clients), requests, ctx.Value("b", False) if partition else None),
    )


def index_count(index):
    def fields(reply):
        return dict(zip(reply[::2], reply[1::2], strict=True))

    if index.api == "vsim":
        return int(index.c("VCARD", index.name))
    if index.api == "idx":
        for row in index.c("IDX.LIST"):
            meta = fields(row)
            if meta[b"name"] == index.name.encode() and meta[b"state"] == b"ready":
                return int(meta[b"entries"])
        return None
    info = fields(index.c("FT.INFO", index.name))
    if int(info.get(b"indexing", 0)):
        return None
    return int(info[b"num_docs"])


def ready_index(index, train, wait_seconds=None):
    deadline = time.monotonic() + (wait_seconds or 120)
    sock = index.c.sock if wait_seconds else None
    previous = sock.gettimeout() if sock else None
    try:
        while True:
            remaining = deadline - time.monotonic()
            require(remaining > 0, "index cardinality did not converge")
            if sock:
                sock.settimeout(remaining)
            if index_count(index) == len(train):
                break
            time.sleep(0.1)
    finally:
        if sock:
            sock.settimeout(previous)
    # ANN can miss a self-match. Check source bytes independently of ranking.
    probes = []
    for i in sorted(
        {0, len(train) - 1, *range(0, len(train), max(1, len(train) // 64))}
    ):
        q = train[i]
        key = (index.prefix + str(i)).encode()
        if index.api == "vsim":
            actual = index.c("VEMB", index.name, key)
            require(isinstance(actual, list) and len(actual) == len(q), "missing vector")
            direction = v.unit(tuple(map(float, actual)))
            require(
                all(math.isclose(a, b, abs_tol=1e-5) for a, b in zip(direction, v.unit(q), strict=True)),
                "wrong vector direction",
            )
        else:
            require(index.c("HGET", key, "v") == v.blob(q), "wrong vector bytes")
        reply = index.c(*index.query(q, 1))
        hit = index.decode(reply, 1)[0]
        cosine = math.fsum(a * b for a, b in zip(v.unit(train[hit]), v.unit(q), strict=True))
        require(math.isfinite(cosine), "invalid self-query cosine")
        probes.append([i, hit, cosine])
    return probes


def exercise(index, proc, port, inputs, plan, epoch, loader, wait_seconds=None):
    train, q, truth, ties = inputs
    require(digest(loader) == plan["loader"]["binary"], "vector loader changed")
    start, peak = ingest(loader, index, port, train, proc)
    loaded = time.perf_counter_ns()
    visibility = ready_index(index, train, wait_seconds)
    ready = time.perf_counter_ns()
    pss = measure.memory(proc.pid)["Pss"]
    build = dict(
        indexed=len(train),
        acknowledged=len(train),
        visibility=visibility,
        epoch=epoch,
        insert_ns=loaded - start,
        sampled_peak_pss_kib=max(peak, pss),
        load_and_probe_ns=ready - start,
        pss_kib=pss,
    )
    probes = []
    requests = {
        i: [pack(index.query(x, 10, ef)) for x in q] for i, ef in enumerate(CANDIDATES)
    }
    with pool_for(port, 1, requests) as pool:
        for i, ef in enumerate(CANDIDATES):
            try:
                for x in q[:8]:
                    index.decode(index.c(*index.query(x, 10, ef)), 10)
            except v.ReplyError as e:
                if not ef or not any(
                    w in str(e).lower()
                    for w in ("syntax", "unknown argument", "unsupported option")
                ):
                    raise
                probes.append(dict(recall=-1, unsupported=True))
                continue
            probes.append(
                window(pool, 1, index, i, list(range(128)), train, q, truth, proc, ties)
            )
    selection = choose(probes)
    points = [i for i, probe in enumerate(probes) if not probe.get("unsupported")]
    require(points, "no supported vector query")
    offset = epoch % len(points)
    points = points[offset:] + points[:offset]
    series = {str(i): {} for i in points}
    for clients in plan["clients"]:
        with pool_for(port, clients, requests) as pool:
            for candidate in points:

                def run(order):
                    return window(
                        pool,
                        clients,
                        index,
                        candidate,
                        order,
                        train,
                        q,
                        truth,
                        proc,
                        ties,
                    )

                run(list(range(128)))
                rounds, controls = [], []
                for r in range(epoch * 4, epoch * 4 + 4):
                    order = list(range(128, len(q))) * plan["repeats"]
                    random.Random(2026 + r).shuffle(order)
                    rounds.append(run(order))
                    if r in CONTROLS:
                        controls.append(run(order))
                series[str(candidate)][str(clients)] = dict(
                    rounds=rounds, controls=controls
                )
    return dict(
        status="ok", build=build, probes=probes, selection=selection, series=series
    )


def journal(root, private, plan_sha):
    root.mkdir(exist_ok=True)

    def save(key, fn):
        path = root / (key + ".json")
        if not path.with_suffix(".sig").exists():
            value = fn()
            checkpoint.write(path, canonical(dict(plan=plan_sha, key=key, value=value)))
            checkpoint.write(
                path.with_suffix(".sig"),
                attest.openssl(
                    "dgst", "-sha256", "-sign", "/dev/stdin", path, data=private
                ),
            )
        attest.verify_local(path)
        obj = json.loads(path.read_bytes())
        require(obj["plan"] == plan_sha and obj["key"] == key, "wrong checkpoint")
        return obj["value"]

    return save


def stability(index, proc, queries, truth, ef, ties, seconds=300):
    cmds = [index.query(q, 10, ef) for q in queries]
    blocks = []
    start = time.monotonic()
    while time.monotonic() - start < seconds:
        t = time.monotonic()
        ns = []
        correct = 0
        while time.monotonic() - t < min(10, seconds):
            i = len(ns) % len(cmds)
            before = time.perf_counter_ns()
            raw = index.c(*cmds[i])
            ns.append(time.perf_counter_ns() - before)
            correct += credit(truth[i], index.decode(raw, 10), ties.get(str(i + 128)))
        blocks.append(
            dict(
                seconds=time.monotonic() - t,
                count=len(ns),
                recall=correct / (len(ns) * 10),
                p99_us=sorted(ns)[math.ceil(0.99 * len(ns)) - 1] / 1000,
                pss_kib=measure.memory(proc.pid)["Pss"],
            )
        )
    return dict(ef=ef, blocks=blocks)


def recovery(engine, cores, folder, api):
    persistent = fleet.engine_for(engine, "always")
    if persistent is None:
        return dict(status="unsupported")
    folder.mkdir()
    if engine["project"] == "kevy":
        fleet.configure(folder, persistent)
    with service(persistent, cores, folder, crash=True) as (proc, port):
        confirmation = fleet.confirm(port, persistent)
        with closing(v.Client(port, "crash", v.Silent(), 30)) as c:
            idx = v.Index(c, api, 4, audit=True)
            for i in range(8):
                idx.put(i, (8 - i, i, 0, 0))
            idx.put(0, (-1, 0, 0, 0))
            idx.remove(3)
            idx.wait((1, 0, 0, 0), [1, 2, 4, 5, 6, 7, 0])
            idx.contents([3])
            proc.kill()
            proc.wait(10)
            require(proc.returncode == -9, "not a controlled termination")
    t = time.perf_counter_ns()
    with service(persistent, cores, folder) as (_, port):
        with closing(v.Client(port, "restart", v.Silent(), 30)) as c:
            idx.c = c
            v.recovered(idx)
            verified = time.perf_counter_ns()
    return dict(
        status="passed", confirmation=confirmation, restart_and_verify_ns=verified - t
    )


def provision(specs, cache, offline):
    """Optional pinned standalone server assets, never installed system-wide."""
    import re
    import shutil

    prepared = {}
    for name, spec in specs.items():
        if not isinstance(spec, dict):
            prepared[name] = spec
            continue
        project = spec["preset"]
        require(
            project in auto.COMMANDS
            and re.fullmatch("[0-9a-f]{64}", spec["sha256"])
            and spec["url"].startswith("https://"),
            "invalid server asset",
        )
        cache.mkdir(mode=0o700, parents=True, exist_ok=True)
        binary = cache / spec["sha256"]
        if not binary.exists():
            require(not offline, "missing pinned server")
            with tempfile.TemporaryDirectory(dir=cache) as directory:
                tmp = Path(directory) / "asset"
                with (
                    urlopen(spec["url"], timeout=90) as response,
                    tmp.open("wb") as out,
                ):
                    require(response.url.startswith("https://"), "unexpected redirect")
                    shutil.copyfileobj(response, out)
                require(digest(tmp) == spec["sha256"], "unexpected server digest")
                tmp.chmod(0o700)
                tmp.replace(binary)
        require(digest(binary) == spec["sha256"], "changed cached server")
        prepared[name] = [str(binary.resolve()), *auto.COMMANDS[project][1]]
    return prepared


DEFAULT_SERVICES = ("nazo", "redis", "kividb", "dragonfly", "kevy")


def engines(config, offline=False):
    if config is None:
        from linux_suite import servers

        result = servers(list(DEFAULT_SERVICES), offline)
        for engine in result.values():
            engine["module_hashes"] = {
                p: h
                for p, h in engine["distribution"]["files"].items()
                if p.endswith(".so")
            }
        return result
    specs = json.loads(config.read_bytes())
    prepared = (
        provision(specs, config.resolve().parent / ".vector-bin", offline)
        if specs
        else specs
    )
    cfg, missing = auto.config(prepared)
    require(not set(missing) - {"memtier_benchmark"}, "missing server binary")
    result = cfg["engines"]
    require(result, "no installed services")
    for name, engine in result.items():
        if specs and isinstance(specs[name], dict):
            engine["project"] = specs[name]["preset"]
        argv = engine["argv"]
        engine["module_hashes"] = {
            argv[i + 1]: digest(argv[i + 1])
            for i, a in enumerate(argv)
            if a == "--loadmodule"
        }
    return result


def freeze(root, services, source, formal, inputs):
    cpus = two_hour.discover()
    host = bench.host(cpus["server_cpus"] + cpus["client_cpus"])
    info = hardware.collect(dict(**cpus, host=host, disk=str(root)))
    info["before"] = hardware.snapshot()
    size = len(cpus["server_cpus"])
    jobs = {}
    for i, count in enumerate(increments.tiers(size)):
        names = sorted(services)
        for name in names[i % len(names) :] + names[: i % len(names)]:
            jobs[f"{count}-{name}"] = [name, count]
    return dict(
        protocol="resp-vector-v3",
        readiness="source-readback-v1",
        loader=build_loader(root),
        repeats=8,
        expected=inputs[2],
        ties=inputs[3],
        count=len(inputs[0]),
        dim=inputs[0].shape[1],
        metric="cosine",
        k=10,
        rounds=12,
        stability_seconds=300,
        formal=formal,
        environment=increments.environment(info),
        clients=sorted(
            {
                1,
                min(4, len(cpus["client_cpus"])),
                min(16, len(cpus["client_cpus"])),
                min(32, len(cpus["client_cpus"])),
            }
        ),
        jobs=jobs,
        order=list(jobs),
        dataset=digest(source),
        driver=bench.source(),
        servers={
            n: dict(
                binary=digest(e["argv"][0]),
                args=hashlib.sha256(canonical(e)).hexdigest(),
            )
            for n, e in services.items()
        },
        vector=digest(Path(v.__file__)),
        signer=digest(root / "signer.pem"),
    )


def signed(root, name, data, private, formal):
    path = root / (name + ".json")
    if not path.exists():
        checkpoint.write(path, canonical(data))
    require(path.read_bytes() == canonical(data), "frozen evidence changed")
    if (
        not path.with_suffix(".sig").exists()
        or formal
        and not path.with_suffix(".tsr").exists()
    ):
        require(
            attest.sign(path, private, formal) == ("verified" if formal else "offline"),
            "timestamp unavailable",
        )
    attest.verify_local(path)
    if formal:
        attest.verify_time(path)


@contextmanager
def diagnostic_folder(root, job, epoch):
    import shutil

    with tempfile.TemporaryDirectory(dir=root) as tmp:
        try:
            yield tmp
        except Exception:
            for log in Path(tmp).rglob("server.log"):
                shutil.copyfile(log, root / f"{job}-{epoch}-{time.time_ns()}.log")
            raise


def run(root, source, services, formal, retry=False, *, allow_capability=False):
    def check_results():
        if allow_capability and all(item["status"] == "unsupported" for _, item in records(root)):
            return verify(root, formal, capability_only=True)
        return verify(root, formal)

    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    key = root / "resume.pem"
    if not key.exists():
        require(not (root / "plan.json").exists(), "missing recovery key")
        checkpoint.write(key, attest.keys(root))
    private = key.read_bytes()
    original = digest(source)
    inputs = dataset(source)
    plan = freeze(root, services, source, formal, inputs)
    require(
        original == plan["dataset"], "input changed during ground truth computation"
    )
    amendment = None
    if retry:
        require(formal and (root / "start").is_file(), "requires an existing formal run")
        frozen = json.loads((root / "plan.json").read_bytes())
        updated = plan["driver"]
        plan["driver"] = frozen["driver"]
        require(set(updated) == set(plan["driver"]) and all(
            updated[k] == sha or k in ("vector_run.py", "vector_report.py", "test_vectors.py")
            for k, sha in plan["driver"].items()), "other driver changes")
    signed(root, "plan", plan, private, formal)
    if (root / "COMPLETE.json").exists():
        signed(
            root,
            "COMPLETE",
            json.loads((root / "COMPLETE.json").read_bytes()),
            private,
            formal,
        )
        check_results()
        return inputs
    start = root / "start"
    if not start.exists():
        checkpoint.write(start, str(time.time_ns()).encode())
    plan_sha = digest(root / "plan.json")
    env = plan["environment"]
    os.sched_setaffinity(0, env["client"])
    require(digest(source) == plan["dataset"], "dataset changed")
    save = journal(root, private, plan_sha)
    if retry:
        path = root / "readiness.json"
        if path.exists():
            amendment = json.loads(path.read_bytes())
            require(amendment["driver"] == updated and amendment["plan"] == plan_sha,
                    "different amendment")
        else:
            failures = {}
            for job in plan["order"]:
                if (root / (job + "-build-0.sig")).exists():
                    continue
                logs = [f for f in root.glob(job + "-*.log")
                        if f.read_bytes().endswith(b"TimeoutError: timed out\n")
                        and any(marker in f.read_bytes() for marker in (
                            b"while index_count(index)", b"if index_count(index) == len(train):"))]
                require(logs, "unrelated failure or still pending: " + job)
                failures[job] = sorted(digest(f) for f in logs)
            require(failures, "no cardinality timeout")
            amendment = dict(plan=plan_sha, driver=updated, failures=failures, seconds=1800)
        signed(root, "readiness", amendment, private, True)
    errors = {}
    partial = root / (RESULT + ".partial")
    with gzip.GzipFile(
        filename=str(partial), mode="wb", compresslevel=3, mtime=0
    ) as output:
        collect(root, services, inputs, plan, save, output, errors, amendment)
    require(not errors, "incomplete jobs " + str(errors))
    checkpoint.sync(partial)
    os.replace(partial, root / RESULT)
    checkpoint.sync(root)
    signed(
        root,
        "COMPLETE",
        dict(
            plan=plan_sha,
            **({"readiness": digest(root / "readiness.json")} if amendment else {}),
            results=digest(root / RESULT),
            start=int(start.read_text()),
            end=time.time_ns(),
        ),
        private,
        formal,
    )
    check_results()
    return inputs


def collect(root, services, inputs, plan, save, output, errors, amendment=None):
    env = plan["environment"]
    for job in plan["order"]:
        name, count = plan["jobs"][job]
        cores = env["server"][:count]
        engine = services[name]

        def execute(epoch):
            if amendment:
                require(job in amendment["failures"], "missing original checkpoint")
            verify_files(engine["module_hashes"])
            require(
                digest(engine["argv"][0]) == plan["servers"][name]["binary"],
                "binary changed",
            )
            with diagnostic_folder(root, job, epoch) as tmp:
                folder = Path(tmp)
                with (
                    service(engine, cores, folder) as (proc, port),
                    closing(v.Client(port, "setup", v.Silent(), 60)) as c,
                ):
                    for api in ("ft", "vsim", "idx"):
                        try:
                            v.check(c, api)
                        except v.ReplyError as e:
                            if "unknown command" in str(e).lower() and getattr(
                                e, "request", ""
                            ) in ("VADD", "FT.CREATE", "IDX.CREATE"):
                                continue
                            raise
                        break
                    else:
                        return dict(status="unsupported")
                    v.boundary(c, api)
                    # The entire private process and directory are discarded here.
                    # Deleting a million keys first adds work and can trigger persistence.
                    idx = v.Index(c, api, inputs[0].shape[1])
                    result = exercise(
                        idx,
                        proc,
                        port,
                        inputs,
                        plan,
                        epoch,
                        root / "vector-load",
                        amendment["seconds"] if amendment else None,
                    )
                    result["api"] = api
                    if epoch == 0 and count == len(env["server"]):
                        point = next(
                            (
                                i
                                for i in reversed(list(result["selection"].values()))
                                if i is not None
                            ),
                            0,
                        )
                        result["stability"] = stability(
                            idx,
                            proc,
                            inputs[1][128:],
                            inputs[2][128:],
                            CANDIDATES[point],
                            inputs[3],
                        )
                    del idx
                if epoch == 0 and count == len(env["server"]):
                    result["recovery"] = recovery(
                        engine, cores, folder / "recovery", api
                    )
                return result

        try:
            # One atomic checkpoint per fresh process/index. Never splice a
            # partial epoch into a rebuilt graph after interruption.
            base = save(job + "-build-0", lambda: execute(0))
            if base["status"] == "ok":
                base["builds"] = [base["build"]]
                base["extra_probes"] = []
                for epoch in (1, 2):
                    extra = save(f"{job}-build-{epoch}", lambda e=epoch: execute(e))
                    require(
                        extra.get("api") == base["api"]
                        and extra["series"].keys() == base["series"].keys(),
                        "API or EF changed",
                    )
                    base["builds"].append(extra["build"])
                    base["extra_probes"].append(extra["probes"])
                    for candidate, series in base["series"].items():
                        for clients, record in series.items():
                            for key in ("rounds", "controls"):
                                record[key].extend(
                                    extra["series"][candidate][clients][key]
                                )
            output.write(canonical([job, base]) + b"\n")
            print(job, base["status"], flush=True)
        except Exception as exc:
            import traceback

            errors[job] = type(exc).__name__
            (root / f"{job}-{time.time_ns()}.log").write_text(traceback.format_exc())
            print(job, "failed", exc, flush=True)


def replay_neighbors(root, inputs):
    train, q, truth, ties = inputs
    for _, item in records(root):
        if item["status"] != "ok":
            continue
        for build in item.get("builds", []):
            for i, hit, cosine in build.get("visibility", []):
                score = math.fsum(a * b for a, b in zip(v.unit(train[hit]), v.unit(train[i]), strict=True))
                require(math.isclose(score, cosine, abs_tol=1e-12), "self-query mismatch")
        windows = [
            r
            for probes in (item["probes"], *item.get("extra_probes", []))
            for r in probes
            if not r.get("unsupported")
        ]
        for series in item["series"].values():
            for sample in series.values():
                windows.extend(sample["rounds"] + sample["controls"])
        for r in windows:
            ids = r["query_order"]
            require(
                validate_neighbors(train, q, truth, ids, r["hits"], ties)
                == r["recall"],
                "cannot replay neighbors",
            )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=["run", "review"])
    p.add_argument("root", type=Path)
    p.add_argument("--services", type=Path)
    p.add_argument("--data", type=Path, default=Path("glove-100-angular.hdf5"))
    p.add_argument("--offline", action="store_true")
    p.add_argument("--retry-readiness", action="store_true")
    p.add_argument("--export", type=Path)
    args = p.parse_args()
    if args.export and args.offline:
        p.error("offline results cannot be exported")
    if args.action == "review":
        if args.data.exists():
            plan = json.loads((args.root / "plan.json").read_bytes())
            inputs = dataset(args.data)
            require(
                digest(args.data) == plan["dataset"]
                and inputs[2] == plan["expected"]
                and inputs[3] == plan["ties"],
                "dataset or truth mismatch",
            )
            replay_neighbors(args.root, inputs)
        if args.export:
            require(
                args.data.is_file() and not args.offline,
                "formal export requires original dataset",
            )
            from vector_report import stage

            rows = stage(args.root, args.export)
        else:
            rows = verify(args.root, not args.offline)
        print(json.dumps(rows, indent=2))
        return
    import fcntl
    import shutil

    with open("/tmp/nazo-resp-benchmark.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if not args.data.exists():
            require(
                not args.offline and args.data.name == "glove-100-angular.hdf5",
                "missing dataset",
            )
            with (
                tempfile.NamedTemporaryFile(dir=args.data.parent, delete=False) as tmp,
                urlopen(SOURCE, timeout=90) as response,
            ):
                shutil.copyfileobj(response, tmp)
            Path(tmp.name).replace(args.data)
        inputs = run(
            args.root.resolve(),
            args.data,
            engines(args.services, args.offline),
            not args.offline,
            args.retry_readiness,
        )
        if args.export:
            from vector_report import stage

            plan = json.loads((args.root / "plan.json").read_bytes())
            require(digest(args.data) == plan["dataset"], "dataset changed")
            replay_neighbors(args.root, inputs)
            stage(args.root, args.export)


if __name__ == "__main__":
    main()
