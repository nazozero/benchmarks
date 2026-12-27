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
from correctness.features import verify_files, verify_loaded
from measure import require
from suite import canonical, digest
from vector_report import CANDIDATES, CONTROLS, ROUNDS, choose, verify

SOURCE = "https://ann-benchmarks.com/glove-100-angular.hdf5"


def dataset(path, n=512, k=10):
    import h5py
    import numpy as np

    with h5py.File(path, "r") as f:
        require(f.attrs["distance"] in ("angular", b"angular"), "angular data required")
        train = np.asarray(f["train"], dtype="<f4")
        query = np.asarray(f["test"][:n], dtype="<f4")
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
        top = np.argsort(-values, axis=1, kind="stable")[:, :k]
        scores = np.take_along_axis(values, top, axis=1)
        ids = np.take_along_axis(candidates, top, axis=1)
    return train, query, ids.tolist()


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


def worker_init(port, gate):
    global connection, barrier
    connection = v.Client(port, "load", v.Silent(), 30)
    barrier = gate


def worker(cmds):
    barrier.wait(timeout=60)
    start = time.perf_counter_ns()
    cpu = time.process_time_ns()
    samples = []
    for cmd in cmds:
        t = time.perf_counter_ns()
        reply = connection(*cmd)
        samples.append((time.perf_counter_ns() - t, reply))
    return start, time.perf_counter_ns(), time.process_time_ns() - cpu, samples


def window(pool, clients, index, commands, order, train, q, truth, proc):
    cpu = measure.cpu(proc.pid)
    groups = [order[i::clients] for i in range(clients)]
    tasks = [pool.submit(worker, [commands[j] for j in g]) for g in groups]
    results = [t.result(timeout=120) for t in tasks]
    cpu = measure.cpu(proc.pid) - cpu
    elapsed = max(r[1] for r in results) - min(r[0] for r in results)
    timings = []
    hits = []
    indices = []
    for g, (_, _, _, samples) in zip(groups, results, strict=True):
        for i, (ns, reply) in zip(g, samples, strict=True):
            timings.append(ns)
            indices.append(i)
            hits.append(index.decode(reply, len(truth[i])))
    recall = v.assess(train, [q[i] for i in indices], [truth[i] for i in indices], hits)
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


def pool_for(port, clients):
    ctx = mp.get_context("spawn")
    return ProcessPoolExecutor(
        clients,
        mp_context=ctx,
        initializer=worker_init,
        initargs=(port, ctx.Barrier(clients)),
    )


def exercise(index, proc, port, inputs, plan, save):
    train, q, truth = inputs
    start = time.perf_counter_ns()
    peak = measure.memory(proc.pid)["Pss"]
    for i, x in enumerate(train):
        index.put(i, x)
        if i % 4096 == 0:
            peak = max(peak, measure.memory(proc.pid)["Pss"])
    loaded = time.perf_counter_ns()
    for i in sorted(
        {0, len(train) - 1, *range(0, len(train), max(1, len(train) // 64))}
    ):
        index.wait(train[i], [i])
    ready = time.perf_counter_ns()
    build = dict(
        insert_ns=loaded - start,
        sampled_peak_pss_kib=max(peak, measure.memory(proc.pid)["Pss"]),
        load_and_probe_ns=ready - start,
        pss_kib=measure.memory(proc.pid)["Pss"],
    )
    probes = []
    with pool_for(port, 1) as pool:
        for ef in CANDIDATES:
            cmds = [index.query(x, 10, ef) for x in q]
            try:
                for cmd in cmds[:8]:
                    index.decode(index.c(*cmd), 10)
            except v.ReplyError as e:
                if not ef or not any(
                    w in str(e).lower()
                    for w in ("syntax", "unknown argument", "unsupported option")
                ):
                    raise
                probes.append(dict(recall=-1, unsupported=True))
                continue
            probes.append(
                window(pool, 1, index, cmds, list(range(128)), train, q, truth, proc)
            )
    selection = save(
        "calibration", lambda: dict(probes=probes, selection=choose(probes))
    )
    probes, selection = selection["probes"], selection["selection"]
    winners = [i for i, probe in enumerate(probes) if not probe.get("unsupported")]
    require(winners, "no calibrated point reaches minimum recall")
    series = {}
    for candidate in winners:
        cmds = [index.query(x, 10, CANDIDATES[candidate]) for x in q]
        series[str(candidate)] = {}
        for clients in plan["clients"]:
            with pool_for(port, clients) as pool:

                def run(order):
                    return window(
                        pool, clients, index, cmds, order, train, q, truth, proc
                    )

                run(list(range(128)))
                rounds = []
                controls = []
                for r in range(ROUNDS):
                    order = list(range(128, len(q)))
                    random.Random(2026 + r).shuffle(order)
                    key = f"{candidate}-{clients}-{r}"
                    rounds.append(save(key, lambda: run(order)))
                    if r in CONTROLS:
                        controls.append(save(key + "-aa", lambda: run(order)))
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


def stability(index, proc, queries, truth, ef, seconds=300):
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
            correct += len(set(index.decode(raw, 10)) & set(truth[i]))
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
            idx = v.Index(c, api, 4)
            for i in range(8):
                idx.put(i, (8 - i, i, 0, 0))
            idx.put(0, (-1, 0, 0, 0))
            idx.remove(3)
            proc.kill()
            proc.wait(10)
            require(proc.returncode == -9, "not a controlled termination")
    t = time.perf_counter_ns()
    with service(persistent, cores, folder) as (_, port):
        with closing(v.Client(port, "restart", v.Silent(), 30)) as c:
            idx.c = c
            idx.wait((1, 0, 0, 0), [1, 2, 4, 5, 6, 7, 0])
            idx.expect((-1, 0, 0, 0), [0])
            idx.expect((5, 3, 0, 0), [2, 4, 1, 5, 6, 7, 0])
            idx.put(3, (1, 0, 0, 0))
            idx.wait((1, 0, 0, 0), [3])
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


def engines(config, offline=False):
    specs = json.loads(config.read_bytes()) if config else None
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
        project = engine["project"]
        if project == "garnet":
            engine["argv"].append("--enable-vector-set-preview")
        if project == "valkey":
            for path in [
                Path("/usr/lib/valkey/libsearch.so"),
                Path("/usr/local/lib/valkey/libsearch.so"),
            ]:
                if path.is_file():
                    engine["argv"] += ["--loadmodule", str(path)]
                    break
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
        protocol="resp-vector-v1",
        expected=inputs[2],
        count=len(inputs[0]),
        dim=inputs[0].shape[1],
        metric="cosine",
        k=10,
        rounds=12,
        stability_seconds=300,
        formal=formal,
        environment=increments.environment(info),
        clients=sorted(
            {1, min(4, len(cpus["client_cpus"])), min(16, len(cpus["client_cpus"]))}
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


def run(root, source, services, formal):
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
    signed(root, "plan", plan, private, formal)
    if (root / "COMPLETE.json").exists():
        signed(
            root,
            "COMPLETE",
            json.loads((root / "COMPLETE.json").read_bytes()),
            private,
            formal,
        )
        verify(root, formal)
        return
    start = root / "start"
    if not start.exists():
        checkpoint.write(start, str(time.time_ns()).encode())
    plan_sha = digest(root / "plan.json")
    env = plan["environment"]
    os.sched_setaffinity(0, env["client"])
    require(digest(source) == plan["dataset"], "dataset changed")
    save = journal(root, private, plan_sha)
    results = {}
    errors = {}
    for job in plan["order"]:
        name, count = plan["jobs"][job]
        cores = env["server"][:count]
        engine = services[name]

        def execute():
            verify_files(engine["module_hashes"])
            require(
                digest(engine["argv"][0]) == plan["servers"][name]["binary"],
                "binary changed",
            )
            with tempfile.TemporaryDirectory(dir=root) as tmp:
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
                    with closing(v.Index(c, api, inputs[0].shape[1])) as idx:
                        result = exercise(
                            idx,
                            proc,
                            port,
                            inputs,
                            plan,
                            lambda k, f: save(job + "-" + k, f),
                        )
                        result["api"] = api
                        if count == len(env["server"]):
                            point = next(
                                (
                                    i
                                    for i in reversed(
                                        list(result["selection"].values())
                                    )
                                    if i is not None
                                ),
                                0,
                            )
                            result["stability"] = save(
                                job + "-stable",
                                lambda: stability(
                                    idx,
                                    proc,
                                    inputs[1][128:],
                                    inputs[2][128:],
                                    CANDIDATES[point],
                                ),
                            )
                if count == len(env["server"]):
                    result["recovery"] = recovery(
                        engine, cores, folder / "recovery", api
                    )
                return result

        try:
            results[job] = save("job-" + job, execute)
            print(job, results[job]["status"], flush=True)
        except Exception as exc:
            import traceback

            errors[job] = type(exc).__name__
            (root / f"{job}-{time.time_ns()}.log").write_text(traceback.format_exc())
            print(job, "failed", exc, flush=True)
    require(not errors, "incomplete jobs " + str(errors))
    checkpoint.write(
        root / "results.json.gz", gzip.compress(canonical(results), mtime=0)
    )
    signed(
        root,
        "COMPLETE",
        dict(
            plan=plan_sha,
            results=digest(root / "results.json.gz"),
            start=int(start.read_text()),
            end=time.time_ns(),
        ),
        private,
        formal,
    )
    verify(root, formal)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=["run", "review"])
    p.add_argument("root", type=Path)
    p.add_argument("--services", type=Path)
    p.add_argument("--data", type=Path, default=Path("glove-100-angular.hdf5"))
    p.add_argument("--offline", action="store_true")
    p.add_argument("--export", type=Path)
    args = p.parse_args()
    if args.action == "review":
        if args.data.exists():
            plan = json.loads((args.root / "plan.json").read_bytes())
            require(
                digest(args.data) == plan["dataset"]
                and dataset(args.data)[2] == plan["expected"],
                "dataset or truth mismatch",
            )
        if args.export:
            require(
                args.data.is_file() and not args.offline,
                "formal export requires original dataset",
            )
            from vector_report import stage

            stage(args.root, args.export)
        print(json.dumps(verify(args.root, not args.offline), indent=2))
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
        run(
            args.root.resolve(),
            args.data,
            engines(args.services, args.offline),
            not args.offline,
        )
        if args.export:
            from vector_report import stage

            stage(args.root, args.export)


if __name__ == "__main__":
    main()
