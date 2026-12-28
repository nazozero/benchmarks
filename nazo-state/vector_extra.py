"""Supplemental track. Separate signed checkpoints; never replaces GloVe data."""

import argparse
from statistics import median
import json
import math
import os
import random
import subprocess
import time
import traceback
from contextlib import closing
from pathlib import Path


import vector_run as vr
from vector_run import v, require, digest, canonical, attest, checkpoint, pack
from vector_report import audit_window, CONTROLS, RETIRED

URL = "https://huggingface.co/datasets/Qdrant/arxiv-titles-instructorxl-embeddings/resolve/e68a591508e5b5971fff2c272bbd772cd6f6395b/data/part-{part:02d}-arxiv-titles-instructorxl.parquet"
HASHES = (
    "d8f832e88845ec096234fe043a1a1daf9e09cb2ae6b18d555927611062f310e5",
    "744b4fbae85f617e2a5607c5380651edb7072d02b08f80834bfa2cf7a020bbcc",
)
EFS = (64, 256, 512, 1024)
LIMITS = dict(min_ns=3_000_000_000, min_queries=3072)


def compact(record):
    table = {}
    record["references"] = [table.setdefault(tuple(row),len(table)) for row in record.pop("hits")]
    record["neighbors"] = list(map(list,table))
    return record


def expand(record):
    table = record["neighbors"]
    refs = record["references"]
    require(all(type(i) is int and 0<=i<len(table) for i in refs), "invalid neighbor reference")
    return dict(record,hits=[table[i] for i in refs])



GLOVE = "544af1d5e84e112cd4749571dcfd8ca109818a572f850af75a3a09e093a953c4"


def fetch_file(url, path, expected):
    if not path.exists():
        tmp = path.with_suffix(".partial")
        subprocess.run(
            [
                "curl",
                "-fsSL",
                "--retry",
                "3",
                "--proto",
                "=https",
                "--max-time",
                "900",
                url,
                "-o",
                tmp,
            ],
            check=True,
        )
        require(digest(tmp) == expected, "download checksum")
        tmp.replace(path)
    require(digest(path) == expected, "dataset checksum")


def dataset(folder, fetch=False):
    import numpy as np
    import pyarrow.parquet as pq

    arrays = []
    for part, (name, size) in enumerate((("titles", 50000), ("query", 512))):
        path = folder / (name + ".parquet")
        if fetch:
            fetch_file(URL.format(part=part), path, HASHES[part])
        require(digest(path) == HASHES[part], "dataset checksum")
        arr = (
            pq.read_table(path, columns=["vector"])
            .column(0)
            .combine_chunks()
            .slice(0, size)
        )
        require(
            len(arr) == size and all(len(x) == 768 for x in arr), "wrong dimensions"
        )
        arrays.append(
            np.ascontiguousarray(
                arr.flatten().to_numpy().reshape(size, 768), dtype="<f4"
            )
        )
    train, q = arrays
    require(
        not set(map(bytes, train)).intersection(map(bytes, q)), "train/test overlap"
    )
    return dict(
        top10=vr.ground_truth(train, q, 512, 10),
        top100=vr.ground_truth(train, q, 512, 100),
        filtered=vr.ground_truth(train[::10], q, 512, 10),
    )


def schedule(epoch):
    for i in range(epoch * 4, epoch * 4 + 4):
        order = list(range(128, 512))
        random.Random(2026 + i).shuffle(order)
        yield i, order
        if i in CONTROLS:
            yield i, order


def choose(probes):
    valid = [x for x in probes if x["recall"] >= 0.95]
    return (
        min(valid, key=lambda x: x["p99_us"])["ef"]
        if valid
        else max(probes, key=lambda x: x["recall"])["ef"]
    )


def calibrate(idx, proc, port, inputs):
    train, q, truth, ties = inputs
    probes = []
    for ef in (None, *EFS):
        frames = [pack(idx.query(x, 10, ef)) for x in q[:128]]
        try:
            idx.decode(idx.c(*idx.query(q[0], 10, ef)), 10)
        except v.ReplyError as e:
            if ef and any(
                x in str(e).lower()
                for x in ("unknown argument", "syntax", "unsupported option")
            ):
                break
            raise
        with vr.pool_for(port, 1, [frames]) as pool:
            r = vr.window(
                pool, 1, idx, 0, list(range(128)), train, q, truth, proc, ties
            )
        probes.append(dict(r, ef=ef))
        if r["recall"] >= 0.95:
            break
    return probes


def filtered_frame(idx, query):
    args = list(idx.query(query, 10))
    if idx.api == "ft":
        args[2] = "(@bucket:{keep})" + args[2][1:]
    elif idx.api == "vsim":
        args.extend(["FILTER", ".bucket == 1"])
    else:
        raise ValueError("no filter adapter")
    return args


def tag(idx, q):
    if idx.api == "idx":
        return False
    try:
        for i in range(0, len(idx.keys), 10):
            key = idx.prefix + str(i)
            if idx.api == "ft":
                v.eq(idx.c("HSET", key, "bucket", "keep"), 1)
            else:
                v.eq(idx.c("VSETATTR", idx.name, key, '{"bucket":1}'), 1)
        end = time.monotonic() + 60
        while True:
            if idx.api == "ft":
                ready = (
                    idx.c("FT.SEARCH", idx.name, "@bucket:{keep}", "LIMIT", 0, 0)[0]
                    == len(idx.keys) // 10
                )
            else:
                ready = True
            if ready:
                break
            require(time.monotonic() < end, "filter indexing timeout")
            time.sleep(0.05)
        ids = idx.decode(idx.c(*filtered_frame(idx, q)), 10)
        require(all(i % 10 == 0 for i in ids), "filter leaked rows")
        return True
    except v.ReplyError as e:
        if any(
            x in str(e).lower()
            for x in ("unknown command", "unknown argument", "unsupported option")
        ):
            return False
        raise


def queries(idx, proc, port, inputs, epoch, clients, ef, filtered=False):
    train, q, truth, ties = inputs
    k = len(truth[0])
    frames = [
        pack(filtered_frame(idx, x) if filtered else idx.query(x, k, ef)) for x in q
    ]
    if filtered:

        class Filter:
            def decode(self, reply, k):
                ids = idx.decode(reply, k)
                require(all(i % 10 == 0 for i in ids), "filter membership")
                return [i // 10 for i in ids]

        decoder = Filter()
    else:
        decoder = idx
    with vr.pool_for(port, clients, [frames]) as pool:

        def run(order):
            return vr.window(
                pool, clients, decoder, 0, order, train, q, truth, proc, ties
            )

        run(list(range(128)))
        limits = LIMITS["min_ns"], LIMITS["min_queries"]
        return [compact(vr.window(pool, clients, decoder, 0, order, train, q,
                                  truth, proc, ties, limits=limits))
                for _,order in schedule(epoch)]


# Ten paired swaps per window, second half undoes the first. Ground truth
# follows the permutation, including ties, without rebuilding an ANN index.
def swaps(seed, size):
    ids = random.Random(seed + 730).sample(range(size), 10)
    return list(zip(ids[::2], ids[1::2])) * 2


def mixed(idx, inputs, seed, order):
    train, q, truth, ties = inputs
    ops = []
    for j, (a, b) in enumerate(swaps(seed, len(train))):
        for i in order[j * 38 : (j + 1) * 38]:
            ops.append(pack(idx.query(q[i], 10)))
        for key, src in ((a, b), (b, a)):
            value = train[src if j < 5 else key]
            name = idx.prefix + str(key)
            args = (
                ("VADD", idx.name, "FP32", v.blob(value), name, "NOQUANT", *idx.metric)
                if idx.api == "vsim"
                else ("HSET", name, "v", v.blob(value))
            )
            ops.append(pack(args))
    replies, latency = [], []
    start = time.perf_counter_ns()
    while True:
        for frame in ops:
            t = time.perf_counter_ns()
            idx.c.sock.sendall(frame)
            replies.append(idx.c.recv())
            latency.append(time.perf_counter_ns()-t)
        elapsed = time.perf_counter_ns()-start
        if elapsed >= LIMITS["min_ns"] and len(replies)//400*380 >= LIMITS["min_queries"]:
            break
    hits = []
    for i, r in enumerate(replies):
        if i % 40 < 38:
            hits.append(idx.decode(r, 10))
        else:
            v.eq(r, 0)
    for a, b in swaps(seed, len(train))[:5]:
        for i in (a, b):
            key = idx.prefix + str(i)
            if idx.api == "vsim":
                values = idx.c("VEMB", idx.name, key)
                require(
                    all(
                        abs(x - y) < 1e-5
                        for x, y in zip(
                            v.unit(list(map(float, values))),
                            v.unit(train[i]),
                            strict=True,
                        )
                    ),
                    "wrong restored vector",
                )
            else:
                v.eq(idx.c("HGET", key, "v"), v.blob(train[i]))
    return compact(dict(hits=hits, latency_ns=latency, elapsed_ns=elapsed))


def mixed_score(inputs, seed, order, record):
    train, q, truth, ties = inputs
    hits = expand(record)["hits"]
    ns = record["latency_ns"]
    cycles, remainder = divmod(len(ns),400)
    require(not remainder and len(hits)==380*cycles and len(hits)>=LIMITS["min_queries"]
            and record["elapsed_ns"]>=LIMITS["min_ns"]
            and all(type(t) is int and t>0 for t in ns)
            and sum(ns)<=record["elapsed_ns"], "mixed timing")
    mapping = {}
    restored = []
    for j, (a, b) in enumerate(swaps(seed, len(train))*cycles):
        restored.extend(
            [[mapping.get(i, i) for i in row] for row in hits[j * 38 : (j + 1) * 38]]
        )
        mapping[a], mapping[b] = mapping.get(b, b), mapping.get(a, a)
    recall = vr.validate_neighbors(train, q, truth, order[:380]*cycles, restored, ties)
    return dict(
        recall=recall,
        ops_s=len(ns)*1e9 / record["elapsed_ns"],
        query_p99_us=sorted(t for i, t in enumerate(ns) if i % 40 < 38)[math.ceil(.99*len(hits))-1] / 1000,
        write_p99_us=sorted(t for i, t in enumerate(ns) if i % 40 >= 38)[math.ceil(.99*20*cycles)-1] / 1000,
    )


def cases(ef, filtered, clients):
    out = [("top10", None), ("top100", None)]
    if ef is not None:
        out.append(("top10", ef))
    if filtered:
        out.append(("filtered", None))
    return {
        f"{name}-{value or 'default'}-{n}": (name, value, n)
        for name, value in out
        for n in clients
    }


def build(root, engine, inputs, plan, job, epoch, first):
    train, q, _, _ = inputs["top10"]
    name, cores = plan["jobs"][job]
    vr.verify_files(engine["module_hashes"])
    require(
        digest(engine["argv"][0]) == plan["servers"][name]["binary"]
        and digest(root / "vector-load") == plan["loader"]["binary"],
        "binary mismatch",
    )
    with vr.diagnostic_folder(root, job, epoch) as tmp, vr.service(
        engine, plan["environment"]["server"][:cores], Path(tmp)
    ) as (proc, port), closing(v.Client(port, "extra", v.Silent(), 60)) as c:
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

        def create(*args):
            if args[0] == "FT.CREATE":
                return c(*args, "bucket", "TAG")
            return c(*args)

        idx = v.Index(create if api == "ft" else c, api, train.shape[1])
        idx.c = c
        start, peak = vr.ingest(root / "vector-load", idx, port, train, proc)
        loaded = time.perf_counter_ns()
        visibility = vr.ready_index(idx, train, 180)
        ready = time.perf_counter_ns()
        pss = vr.measure.memory(proc.pid)["Pss"]
        probes = [] if epoch else calibrate(idx, proc, port, inputs["top10"])
        ef = first["ef"] if epoch else choose(probes)
        filtered = tag(idx, q[0])
        matrix = list(cases(ef, filtered, plan["clients"]).items())
        series = {}
        for key, (kind, value, n) in matrix[epoch:] + matrix[:epoch]:
            series[key] = queries(
                idx, proc, port, inputs[kind], epoch, n, value, kind == "filtered"
            )
        mix = [
            mixed(idx, inputs["top10"], seed, order) for seed, order in schedule(epoch)
        ]
        return dict(
            status="ok",
            api=api,
            ef=ef,
            filtered=filtered,
            probes=probes,
            series=series,
            mix=mix,
            insert_ns=loaded - start,
            ready_ns=ready - start,
            visibility=visibility,
            pss_kib=pss,
            peak_kib=max(pss, peak),
        )


def audit(inputs, plan, value, epoch, first):
    if value["status"] == "unsupported":
        require(
            not epoch and value == dict(status="unsupported"), "invalid unsupported"
        )
        return []
    require(
        value["status"] == "ok"
        and value["api"] in ("ft", "vsim", "idx")
        and value["ready_ns"] >= value["insert_ns"] > 0
        and value["peak_kib"] >= value["pss_kib"] > 0,
        "invalid build",
    )
    train = inputs["top10"][0]
    ids = sorted({0, len(train) - 1, *range(0, len(train), max(1, len(train) // 64))})
    for i, (row, hit, cosine) in zip(ids, value["visibility"], strict=True):
        require(
            row == i
            and 0 <= hit < len(train)
            and math.isclose(
                cosine,
                math.fsum(
                    a * b
                    for a, b in zip(v.unit(train[hit]), v.unit(train[i]), strict=True)
                ),
                abs_tol=1e-12,
            ),
            "visibility mismatch",
        )

    def replay(kind, r, n, seed=None):
        a, b, truth, ties = inputs[kind]
        if seed is not None:
            r = expand(r)
        audit_window(
            r, dict(expected=truth, ties=ties, repeats=1, count=len(a), **LIMITS), n, seed
        )
        require(
            vr.validate_neighbors(a, b, truth, r["query_order"], r["hits"], ties)
            == r["recall"],
            "recall mismatch",
        )

    probes = value["probes"]
    if not epoch:
        require(
            probes
            and [p["ef"] for p in probes] == [None, *EFS][: len(probes)]
            and all(p["recall"] < 0.95 for p in probes[:-1])
            and choose(probes) == value["ef"],
            "calibration changed",
        )
        for r in probes:
            replay("top10", r, 1)
    else:
        require(
            not probes and all(first[k] == value[k] for k in ("ef", "api", "filtered")),
            "configuration drift",
        )
    expected = cases(value["ef"], value["filtered"], plan["clients"])
    require(expected.keys() == value["series"].keys(), "coverage changed")
    for key, (kind, _, n) in expected.items():
        for (seed, _), r in zip(schedule(epoch), value["series"][key], strict=True):
            replay(kind, r, n, seed)
    return [
        mixed_score(inputs["top10"], seed, order, r)
        for (seed, order), r in zip(schedule(epoch), value["mix"], strict=True)
    ]


def manifest(root, inputs, plan, save, *, omit=()):
    results = {}
    failures = {}
    for job in plan["order"]:
        if job in omit:
            continue
        try:
            run_job(root, inputs, plan, save, job, results)
        except Exception as exc:
            failures[job] = str(exc)
            print(job, "failed", exc, flush=True)
    require(not failures, "incomplete jobs " + str(failures))
    return results


def run_job(root, inputs, plan, save, job, results):
    first = None
    scores = {}
    for epoch in range(3):
        key = f"{job}-build-{epoch}"
        value = save(key, job, epoch, first)
        mixed_rows = audit(inputs, plan, value, epoch, first)
        results[key] = digest(root / (key + ".json"))
        if value["status"] == "unsupported":
            break
        if not epoch:
            first = value
        previous = None
        for j, (seed, _) in enumerate(schedule(epoch)):
            if seed == previous:
                continue
            previous = seed
            for k, series in value["series"].items():
                scores.setdefault(k, []).append(series[j])
            scores.setdefault("mix", []).append(mixed_rows[j])
    for k, rows in scores.items():
        require(len(rows) == 12, "round count")
        print(
            job,
            k,
            "min recall",
            min(r["recall"] for r in rows),
            "median ops/s",
            median(r.get("qps", r.get("ops_s")) for r in rows),
            flush=True,
        )


def campaign(root, folder, services=None, deadline=None):
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    inputs = dataset(folder)
    path = root / "plan.json"
    end = root / "COMPLETE.json"
    private = root / "resume.pem"
    if services:
        if not private.exists():
            require(not path.exists(), "missing signing key")
            checkpoint.write(private, attest.keys(root))
        plan = vr.freeze(
            root, services, folder / "titles.parquet", True, inputs["top10"]
        )
        size = len(plan["environment"]["server"])
        reuse = root.parent / "reuse.json"
        if reuse.exists():
            plan["reuse"] = json.loads(reuse.read_bytes())
        plan.update(
            protocol="resp-vector-extra-v2",
            sources=list(HASHES),
            repeats=1,
            **LIMITS,
            clients=sorted({1, max(plan["clients"])}),
            stability_seconds=0,
            jobs={j: p for j, p in plan["jobs"].items() if p[1] == size},
            epochs=3,
            filter_stride=10,
            mix=[95, 5],
            ef_grid=list(EFS),
            target=0.95,
        )
        plan["order"] = list(plan["jobs"])
        vr.signed(root, "plan", plan, private.read_bytes(), True)
        os.sched_setaffinity(0, plan["environment"]["client"])
    attest.verify_local(path)
    stamp = attest.verify_time(path)
    plan = json.loads(path.read_bytes())
    env = plan["environment"]
    maximum = len(env["server"])
    require(
        plan["protocol"] == "resp-vector-extra-v2"
        and all(plan[k]==v for k,v in LIMITS.items())
        and plan["formal"]
        and plan["signer"] == digest(root / "signer.pem")
        and plan["sources"] == list(HASHES)
        and plan["clients"] == sorted({1, min(32, len(env["client"]))})
        and not set(env["server"]) & set(env["client"])
        and maximum > 0
        and plan["rounds"] == 12
        and plan["jobs"] == {f"{maximum}-{k}": [k, maximum] for k in plan["servers"]}
        and sorted(plan["jobs"]) == sorted(plan["order"])
        and plan["jobs"]
        and plan["mix"] == [95, 5]
        and plan["filter_stride"] == 10
        and plan["epochs"] == 3
        and plan["ef_grid"] == list(EFS)
        and plan["target"] == 0.95
        and plan["repeats"] == 1
        and plan["expected"] == inputs["top10"][2]
        and plan["ties"] == inputs["top10"][3],
        "bad supplemental plan",
    )
    start = root / "start"
    if services and not start.exists():
        checkpoint.write(start, str(time.time_ns()).encode())
    sha = digest(path)

    def save(key, job, epoch, first):
        file = root / (key + ".json")
        if services and not end.exists() and not file.with_suffix(".sig").exists():

            def execute():
                for attempt in range(2):
                    if deadline and time.time() >= deadline:
                        raise TimeoutError("budget exhausted")
                    try:
                        result = build(
                            root,
                            services[plan["jobs"][job][0]],
                            inputs,
                            plan,
                            job,
                            epoch,
                            first,
                        )
                        audit(inputs, plan, result, epoch, first)
                        return result
                    except Exception:
                        (root / f"{key}-{time.time_ns()}.log").write_text(
                            traceback.format_exc()
                        )
                        if attempt:
                            raise

            return vr.journal(root, private.read_bytes(), sha)(key, execute)
        attest.verify_local(file)
        obj = json.loads(file.read_bytes())
        require(obj["key"] == key and obj["plan"] == sha, "checkpoint mismatch")
        return obj["value"]

    omit = set()
    # Only the known historical archive may omit these complete services.
    if not services and digest(end) == "043b1f8311b8cce30742fca77b5b65d1f4e017e869817ad63de49f1d4a403625":
        retired = {job for job,(name,_) in plan["jobs"].items() if name in RETIRED}
        if not any(f for job in retired for f in root.glob(job+"-build-*")):
            omit = retired
    hashes = manifest(root, inputs, plan, save, omit=omit)
    if services:
        finish = json.loads(end.read_bytes())["end"] if end.exists() else time.time_ns()
        vr.signed(
            root,
            "COMPLETE",
            dict(plan=sha, files=hashes, start=int(start.read_text()), end=finish),
            private.read_bytes(),
            True,
        )
    attest.verify_local(end)
    seal = json.loads(end.read_bytes())
    require(
        seal["plan"] == sha
        and {k:h for k,h in seal["files"].items() if k.rsplit("-build-",1)[0] not in omit} == hashes
        and int(stamp) * 1e9
        <= seal["start"]
        <= seal["end"]
        < (int(attest.verify_time(end)) + 1) * 1e9,
        "bad seal",
    )


def locked_engine(record):
    return dict(
        record,
        module_hashes={
            p: h
            for p, h in record["distribution"]["files"].items()
            if p.endswith(".so")
        },
    )


def signature(engine):
    files = engine.get("distribution", {}).get("files", {})
    return (
        engine["project"],
        [files.get(a, a) for a in engine["argv"]],
        sorted(files.values()),
        sorted(engine["module_hashes"].values()),
    )


def needs_glove(name, engine, old, covered, previous):
    if name not in covered:
        return True
    signed = old["servers"][name]
    if digest(engine["argv"][0]) != signed["binary"]:
        return True
    if vr.hashlib.sha256(canonical(engine)).hexdigest() == signed["args"]:
        return False
    if name not in previous:
        return True
    prior = locked_engine(previous[name])
    require(
        vr.hashlib.sha256(canonical(prior)).hexdigest() == signed["args"],
        "unsigned prior configuration",
    )
    return signature(engine) != signature(prior)


class BudgetExpired(BaseException):
    pass


def deadline_ns(start_ns, hours):
    require(
        0 < start_ns <= time.time_ns() and math.isfinite(hours) and hours > 0,
        "invalid budget",
    )
    return start_ns + int(hours * 3600e9)


def main():
    import fcntl
    import signal
    from vector_report import verify

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["prepare", "run", "review"])
    parser.add_argument("root", type=Path)
    parser.add_argument("--data", type=Path, default=Path("vector-data"))
    parser.add_argument("--services", type=Path)
    parser.add_argument("--prior-lock", type=Path)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--ordinary", type=Path, help="ordinary campaign COMPLETE.json")
    parser.add_argument("--hours", type=float, default=5)
    args = parser.parse_args()
    folder = args.data.resolve()
    root = args.root.resolve()
    glove = folder / "glove-100-angular.hdf5"
    if args.action == "prepare":
        folder.mkdir(parents=True, exist_ok=True)
        dataset(folder, True)
        fetch_file(vr.SOURCE, glove, GLOVE)
        print("dataset checks passed")
        return
    if args.action == "review":
        campaign(root / "extra", folder)
        supplemental = json.loads((root / "extra/plan.json").read_bytes())
        reuse = supplemental.get("reuse", {})
        full = set(reuse.get("full", supplemental["servers"]))
        require(
            full.isdisjoint(reuse.get("reused", []))
            and full.union(reuse.get("reused", [])) == set(supplemental["servers"]),
            "inconsistent coverage",
        )
        if reuse:
            require(args.baseline is not None, "supply signed baseline for review")
            verify(args.baseline)
            seal = (
                "SUBSET.json"
                if (args.baseline / "SUBSET.json").exists()
                else "COMPLETE.json"
            )
            require(
                digest(args.baseline / "plan.json") == reuse["baseline"]
                and digest(args.baseline / seal) == reuse["seal"],
                "baseline mismatch",
            )
        if full:
            verify(root / "glove", capability_only=all(item["status"]=="unsupported" for _, item in vr.records(root / "glove")))
            p = json.loads((root / "glove/plan.json").read_bytes())
            require(
                p["servers"] == {n: supplemental["servers"][n] for n in full},
                "incomplete GloVe coverage",
            )
            require(p["dataset"] == digest(glove) == GLOVE, "wrong GloVe")
            vr.replay_neighbors(root / "glove", vr.dataset(glove))
        return

    def stop(*_):
        raise BudgetExpired()

    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open("/tmp/nazo-resp-benchmark.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        clock = root / "budget-start"
        if not clock.exists():
            start = time.time_ns()
            if args.ordinary:
                attest.verify_local(args.ordinary)
                attest.verify_time(args.ordinary)
                start = json.loads(args.ordinary.read_bytes())["started_ns"]
            checkpoint.write(clock, str(start).encode())
        deadline = deadline_ns(int(clock.read_text()), args.hours)
        remaining = (deadline - time.time_ns()) / 1e9
        require(remaining > 0, "budget exhausted")
        signal.signal(signal.SIGALRM, stop)
        signal.setitimer(signal.ITIMER_REAL, remaining)
        require(digest(glove) == GLOVE, "wrong GloVe")
        services = vr.engines(args.services)
        for engine in services.values():
            vr.verify_files(engine.get("distribution", {}).get("files", {}))
        full = dict(services)
        require(
            args.baseline or not (root / "reuse.json").exists(),
            "resume requires original baseline",
        )
        if args.baseline:
            verify(args.baseline)
            old = json.loads((args.baseline / "plan.json").read_bytes())
            require(digest(glove) == old["dataset"], "GloVe changed")
            from vector_report import records

            covered = {old["jobs"][job][0] for job, _ in records(args.baseline)}
            cpus = vr.two_hour.discover()
            require(
                len(cpus["server_cpus"]) == len(old["environment"]["server"])
                and len(cpus["client_cpus"]) == len(old["environment"]["client"])
                and vr.bench.host(cpus["server_cpus"] + cpus["client_cpus"])["cpu"]
                .split(":", 1)[-1]
                .strip()
                == old["environment"]["cpu"],
                "incompatible baseline CPU budget or model",
            )
            previous = (
                json.loads(args.prior_lock.read_bytes()) if args.prior_lock else {}
            )
            full = {
                n: e
                for n, e in services.items()
                if needs_glove(n, e, old, covered, previous)
            }
            report = dict(
                baseline=digest(args.baseline / "plan.json"),
                reused=sorted(set(services) - set(full)),
                full=sorted(full),
                hours=args.hours,
                start_ns=int(clock.read_text()),
            )
            for name in ("SUBSET.json", "COMPLETE.json"):
                if (args.baseline / name).is_file():
                    report["seal"] = digest(args.baseline / name)
            saved = root / "reuse.json"
            if not saved.exists():
                checkpoint.write(saved, canonical(report))
            require(saved.read_bytes() == canonical(report), "reuse scope changed")
        print("GloVe:", sorted(full), "Supplement:", sorted(services), flush=True)
        affinity = os.sched_getaffinity(0)
        failures = []
        try:
            if full:
                try:
                    vr.run(root / "glove", glove, full, True, allow_capability=True)
                except Exception as exc:
                    failures.append(str(exc))
                    print("GloVe incomplete", exc, flush=True)
                os.sched_setaffinity(0, affinity)
            campaign(root / "extra", folder, services, deadline / 1e9)
            require(not failures, str(failures))
        except BudgetExpired:
            raise SystemExit(
                "Budget expired. Retained signed builds. No partial release."
            )
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            os.sched_setaffinity(0, affinity)


if __name__ == "__main__":
    main()
