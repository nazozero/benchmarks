"""GloVe high-recall track. No ordinary suite, stability or persistence jobs."""

import argparse
import csv
import json
import os
import random
import time
import traceback
from contextlib import closing
from itertools import pairwise
from pathlib import Path
from statistics import median

import vector_extra as extra
import vector_report as report
import vector_run as vr
from vector_run import attest, checkpoint, digest, require, v

TARGETS = (0.95, 0.99, 0.999)
GRID = (None, 64, 128, 256, 512, 1024, 2048, 4096, 8192)
CAL, TOTAL = 1000, 10000
POLICY = dict(
    protocol="resp-vector-high-v1",
    targets=list(TARGETS),
    grid=list(GRID),
    epochs=3,
    rounds=12,
    controls=list(report.CONTROLS),
    partition=True,
    calibration=CAL,
    query_count=TOTAL,
    repeats=1,
    stability_seconds=0,
    **extra.LIMITS,
)


def schedule(epoch):
    for seed in range(4 * epoch, 4 * epoch + 4):
        order = list(range(CAL, TOTAL))
        random.Random(2026 + seed).shuffle(order)
        yield seed, order, False
        if seed in report.CONTROLS:
            yield seed, order, True


def search(probe):
    """Use only calibration queries. Bracket thresholds, then bisect twice."""
    scores = {}

    def add(ef):
        if ef not in scores:
            scores[ef] = probe(ef)
        return scores[ef]

    for ef in GRID:
        row = add(ef)
        if row is None or row["recall"] >= TARGETS[-1]:
            break
    for target in TARGETS:
        for _ in range(2):
            grid = sorted(x for x in scores if x is not None)
            interval = next(
                (
                    (a, b)
                    for a, b in pairwise(grid)
                    if scores[a]
                    and scores[a]["recall"] < target
                    and (scores[b] is None or scores[b]["recall"] >= target)
                ),
                None,
            )
            if not interval:
                break
            a, b = interval
            add((a + b) // 2)
    valid = [ef for ef, row in scores.items() if row is not None]
    require(valid and scores[None] is not None, "default configuration unavailable")
    chosen = []
    for target in TARGETS:
        eligible = [ef for ef in valid if scores[ef]["recall"] >= target]
        best = max(
            eligible or valid,
            key=lambda ef: (
                0 if eligible else scores[ef]["recall"],
                scores[ef]["qps"],
                -scores[ef]["p99_us"],
            ),
        )
        if best not in chosen:
            chosen.append(best)
    return chosen


def label(ef):
    return "default" if ef is None else str(ef)


def run_index(idx, proc, port, inputs, clients, epoch, first):
    train, q, truth, ties = inputs
    probes = []

    def frames(ef, queries):
        return [vr.pack(idx.query(x, 10, ef)) for x in queries]

    def probe(ef):
        try:
            idx.decode(idx.c(*idx.query(q[0], 10, ef)), 10)
        except v.ReplyError as error:
            if ef is None or not any(
                s in str(error).lower()
                for s in (
                    "unsupported option",
                    "syntax",
                    "unknown argument",
                    "out of range",
                    "exceeds maximum",
                    "must be between",
                    "invalid ef",
                )
            ):
                raise
            probes.append({"ef": ef, "rejected": str(error)[:200]})
            return None
        with vr.pool_for(port, clients, [frames(ef, q[:CAL])]) as pool:
            vr.window(pool, clients, idx, 0, list(range(CAL)), train, q, truth, proc, ties)
            row = vr.window(pool, clients, idx, 0, list(range(CAL)), train, q, truth, proc, ties)
        probes.append({"ef": ef, "sample": extra.compact(row)})
        return row

    chosen = first["chosen"] if first else search(probe)
    series = {}
    offset = epoch % len(chosen)
    for ef in chosen[offset:] + chosen[:offset]:
        with vr.pool_for(port, clients, [frames(ef, q)], partition=True) as pool:
            vr.window(pool, clients, idx, 0, list(range(CAL)), train, q, truth, proc, ties)
            series[label(ef)] = [
                extra.compact(
                    vr.window(
                        pool,
                        clients,
                        idx,
                        0,
                        order,
                        train,
                        q,
                        truth,
                        proc,
                        ties,
                        limits=(POLICY["min_ns"], POLICY["min_queries"]),
                        partition=True,
                    )
                )
                for _, order, _ in schedule(epoch)
            ]
    return {"api": idx.api, "probes": probes, "chosen": chosen, "series": series}


def build(root, engine, inputs, plan, name, epoch, first):
    vr.verify_files(engine["module_hashes"])
    require(
        digest(engine["argv"][0]) == plan["servers"][name]["binary"]
        and digest(root / "vector-load") == plan["loader"]["binary"],
        "binary changed",
    )
    with (
        vr.diagnostic_folder(root, name, epoch) as tmp,
        vr.service(engine, plan["environment"]["server"], Path(tmp)) as (proc, port),
        closing(v.Client(port, "high", v.Silent(), 60)) as c,
    ):
        for api in ("ft", "vsim", "idx"):
            try:
                v.check(c, api)
            except v.ReplyError as error:
                if "unknown command" in str(error).lower() and getattr(error, "request", "") in (
                    "FT.CREATE",
                    "VADD",
                    "IDX.CREATE",
                ):
                    continue
                raise
            break
        else:
            raise ValueError("no supported vector interface")
        v.boundary(c, api)
        idx = v.Index(c, api, inputs[0].shape[1])
        start, peak = vr.ingest(root / "vector-load", idx, port, inputs[0], proc)
        loaded = time.perf_counter_ns()
        visibility = vr.ready_index(idx, inputs[0], 1800)
        ready = time.perf_counter_ns()
        result = run_index(idx, proc, port, inputs, plan["clients"][0], epoch, first)
        return dict(
            result,
            epoch=epoch,
            visibility=visibility,
            insert_ns=loaded - start,
            ready_ns=ready - start,
            peak_kib=peak,
        )


def audit(inputs, plan, value, epoch, first):
    train, q, truth, ties = inputs
    clients = plan["clients"][0]
    require(
        value["epoch"] == epoch
        and value["api"] in ("ft", "vsim", "idx")
        and value["ready_ns"] >= value["insert_ns"] > 0
        and value["peak_kib"] > 0,
        "wrong build",
    )
    checks = value["visibility"]
    require(
        [i for i, _, _ in checks]
        == sorted({0, len(train) - 1, *range(0, len(train), max(1, len(train) // 64))})
        and all(0 <= hit < len(train) and abs(score) <= 1.00001 for _, hit, score in checks),
        "incomplete readiness check",
    )

    def check(record, seed=None):
        row = extra.expand(record)
        report.audit_window(row, plan, clients, seed)
        require(
            vr.validate_neighbors(train, q, truth, row["query_order"], row["hits"], ties)
            == row["recall"],
            "invalid hits",
        )
        return {
            k: v
            for k, v in row.items()
            if k not in ("hits", "neighbors", "references", "query_order", "latency_ns")
        }

    probes = iter(value["probes"])

    def probe(ef):
        item = next(probes, None)
        require(item and item["ef"] == ef, "wrong calibration order")
        if "rejected" in item:
            require(
                ef is not None and item["rejected"] and "sample" not in item, "invalid rejection"
            )
            return None
        return check(item["sample"])

    chosen = first["chosen"] if first else search(probe)
    require(
        next(probes, None) is None
        and value["chosen"] == chosen
        and (not first or first["api"] == value["api"])
        and set(value["series"]) == set(map(label, chosen)),
        "configuration drift",
    )
    return {
        key: [check(row, seed) for (seed, _, _), row in zip(schedule(epoch), records, strict=True)]
        for key, records in value["series"].items()
    }


def summarize(name, epochs):
    rows = []
    for key in epochs[0]:
        rounds, controls = [], []
        for epoch, series in enumerate(epochs):
            for (_, _, aa), sample in zip(schedule(epoch), series[key], strict=True):
                (controls if aa else rounds).append(sample)
        stats = report.summary(rounds, controls)
        stats["cpu_us_per_query"] = median(r["server_cores"] * 1e6 / r["qps"] for r in rounds)
        stats["targets"] = [t for t in TARGETS if stats["min_recall"] >= t]
        rows.append(dict(service=name, ef=key, **stats))
    selected = []
    for t in TARGETS:
        eligible = [r for r in rows if t in r["targets"]]
        best = max(
            eligible or rows,
            key=lambda r: (0 if eligible else r["min_recall"], r["qps"][0], -r["p99_us"][0]),
        )
        selected.append(dict(best, target=t, met=bool(eligible)))
    return {"configurations": rows, "targets": selected}


def validate_plan(plan, inputs):
    env = plan["environment"]
    size = len(env["server"])
    require(
        all(plan[k] == v for k, v in POLICY.items())
        and plan["formal"] is True
        and plan["dataset"] == extra.GLOVE
        and plan["count"] == len(inputs[0]) == 1183514
        and plan["dim"] == inputs[0].shape[1] == 100
        and plan["k"] == 10
        and plan["metric"] == "cosine"
        and plan["loader"]["pipeline"] == 64
        and plan["expected"] == inputs[2]
        and plan["ties"] == inputs[3]
        and len(inputs[2]) == TOTAL
        and size > 0
        and len(env["client"]) >= size
        and not set(env["server"]).intersection(env["client"])
        and plan["clients"] == [min(32, len(env["client"]))]
        and plan["order"] == sorted(plan["servers"])
        and plan["order"]
        and plan["jobs"] == {n: [n, size] for n in plan["servers"]}
        and all(n.isascii() and n.isidentifier() for n in plan["order"])
        and all(len(set(env[k])) == len(env[k]) for k in ("server", "client")),
        "invalid high-recall plan",
    )


def write_summary(root, results):
    checkpoint.write(root / "summary.json", vr.canonical(results))
    with (root / "targets.csv").open("w", newline="", encoding="utf8") as f:
        out = csv.writer(f)
        out.writerow(
            [
                "service",
                "api",
                "target",
                "met",
                "ef",
                "min_recall",
                "median_recall",
                "qps_at_best_recall_if_unmet",
                "qps",
                "qps_lo",
                "qps_hi",
                "p50_us",
                "p95_us",
                "p99_us",
                "cpu_us_per_query",
                "pss_mib",
                "client_busy_pct",
                "aa_qps_pct",
                "aa_p99_pct",
            ]
        )
        for data in results.values():
            for r in data["targets"]:
                out.writerow(
                    [
                        r["service"],
                        data["api"],
                        r["target"],
                        r["met"],
                        r["ef"],
                        r["min_recall"],
                        r["recall"][0],
                        "" if r["met"] else r["qps"][0],
                        *(r["qps"] if r["met"] else ["", "", ""]),
                        r["p50_us"][0],
                        r["p95_us"][0],
                        r["p99_us"][0],
                        r["cpu_us_per_query"],
                        r["pss_mib"],
                        r["client_busy"],
                        r["aa_qps"],
                        r["aa_p99_us"],
                    ]
                )


def campaign(root, source, services=None):
    require(digest(source) == extra.GLOVE, "wrong GloVe file")
    inputs = vr.dataset(source, TOTAL)
    path, end = root / "plan.json", root / "COMPLETE.json"
    running = services is not None
    if running and (not end.exists() or not end.with_suffix(".tsr").is_file()):
        key = root / "resume.pem"
        if not key.exists():
            require(not path.exists(), "missing signing key")
            checkpoint.write(key, attest.keys(root))
        private = key.read_bytes()
        plan = vr.freeze(root, services, source, True, inputs)
        size = len(plan["environment"]["server"])
        plan.update(
            **POLICY,
            clients=[max(plan["clients"])],
            order=sorted(services),
            jobs={n: [n, size] for n in services},
        )
        vr.signed(root, "plan", plan, private, True)
        if not (root / "start").exists():
            checkpoint.write(root / "start", str(time.time_ns()).encode())
    attest.verify_local(path)
    stamp = int(attest.verify_time(path))
    plan = json.loads(path.read_bytes())
    validate_plan(plan, inputs)
    require(plan["signer"] == digest(root / "signer.pem"), "wrong signer")
    sha = digest(path)
    if running:
        os.sched_setaffinity(0, plan["environment"]["client"])
    results, hashes, failures = {}, {}, []
    for name in plan["order"]:
        first, epochs = None, []
        try:
            for epoch in range(3):
                key = f"{name}-build-{epoch}"
                f = root / (key + ".json")
                if running and not end.exists() and not f.with_suffix(".sig").exists():

                    def execute(name=name, epoch=epoch, first=first, key=key):
                        for attempt in range(2):
                            try:
                                value = build(
                                    root, services[name], inputs, plan, name, epoch, first
                                )
                                audit(inputs, plan, value, epoch, first)
                                return value
                            except Exception:
                                (root / f"{key}-{time.time_ns()}.log").write_text(
                                    traceback.format_exc()
                                )
                                if attempt:
                                    raise

                    vr.journal(root, private, sha)(key, execute)
                attest.verify_local(f)
                obj = json.loads(f.read_bytes())
                require(obj["key"] == key and obj["plan"] == sha, "wrong high-recall checkpoint")
                hashes[key] = digest(f)
                value = obj["value"]
                epochs.append(audit(inputs, plan, value, epoch, first))
                if first is None:
                    first = {"chosen": value["chosen"], "api": value["api"]}
                print(key, "verified", flush=True)
            results[name] = dict(api=first["api"], **summarize(name, epochs))
        except Exception:
            if not running or end.exists():
                raise
            traceback.print_exc()
            failures.append(name)
    require(not failures, f"incomplete builds: {failures}")
    if running and (not end.exists() or not end.with_suffix(".tsr").is_file()):
        finish = json.loads(end.read_bytes())["end"] if end.exists() else time.time_ns()
        vr.signed(
            root,
            "COMPLETE",
            {
                "plan": sha,
                "files": hashes,
                "start": int((root / "start").read_text()),
                "end": finish,
            },
            private,
            True,
        )
    attest.verify_local(end)
    seal = json.loads(end.read_bytes())
    require(
        seal["plan"] == sha
        and seal["files"] == hashes
        and stamp * 10**9
        <= seal["start"]
        <= seal["end"]
        < (int(attest.verify_time(end)) + 1) * 10**9,
        "invalid seal",
    )
    write_summary(root, results)
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["run", "review"])
    parser.add_argument("root", type=Path)
    parser.add_argument("--data", type=Path, default=Path("glove-100-angular.hdf5"))
    parser.add_argument("--services", type=Path)
    args = parser.parse_args()
    root = args.root.resolve()
    if args.action == "review":
        campaign(root, args.data)
        return
    import fcntl

    with open("/tmp/nazo-resp-benchmark.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        extra.fetch_file(vr.SOURCE, args.data, extra.GLOVE)
        services = vr.engines(args.services)
        require(
            services and (args.services or set(services) == set(vr.DEFAULT_SERVICES)),
            "incomplete provisioning",
        )
        for engine in services.values():
            vr.verify_files(engine.get("distribution", {}).get("files", {}))
        campaign(root, args.data, services)


if __name__ == "__main__":
    main()
