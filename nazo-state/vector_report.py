"""Scoring and public verification for the independent vector track."""

import json
import math
import random
import statistics as st

import attest
from measure import require
from suite import digest

TARGETS = (0.90, 0.95, 0.99)
CANDIDATES = (None, 16, 64, 256)
ROUNDS = 12
CONTROLS = (2, 8)


def choose(probes):
    """Smallest observed query time at the target on disjoint calibration queries."""
    return {
        str(t): min(
            (i for i, r in enumerate(probes) if r["recall"] >= t),
            key=lambda i: probes[i]["p99_us"],
            default=None,
        )
        for t in TARGETS
    }


def interval(samples):
    require(
        len(samples) == ROUNDS and all(math.isfinite(x) for x in samples),
        "invalid sample",
    )
    rng = random.Random(2026)
    boot = sorted(st.median(rng.choices(samples, k=ROUNDS)) for _ in range(2000))
    return [st.median(samples), boot[49], boot[1949]]


def summary(rounds, aa):
    require(len(rounds) == ROUNDS and len(aa) == 2, "incomplete series")
    out = {
        k: interval([r[k] for r in rounds])
        for k in ("qps", "p50_us", "p95_us", "p99_us", "recall")
    }
    for k in ("qps", "p99_us"):
        out["aa_" + k] = st.median(
            200 * abs(a[k] - rounds[i][k]) / (a[k] + rounds[i][k])
            for a, i in zip(aa, CONTROLS)
        )
    out["client_busy"] = max(r["client_busy"] for r in rounds)
    out["targets"] = [t for t in TARGETS if min(r["recall"] for r in rounds) >= t]
    return out


def verify(root, formal=True):
    plan = root / "plan.json"
    complete = root / "COMPLETE.json"
    for f in (plan, complete):
        attest.verify_local(f)
    p = json.loads(plan.read_bytes())
    m = json.loads(complete.read_bytes())
    require(
        p["protocol"] == "resp-vector-v1"
        and p["signer"] == digest(root / "signer.pem")
        and m["plan"] == digest(plan)
        and m["results"] == digest(root / "results.json"),
        "changed vector evidence",
    )
    if formal:
        require(
            p["formal"]
            and int(attest.verify_time(plan)) * 10**9
            <= m["start"]
            <= m["end"]
            < (int(attest.verify_time(complete)) + 1) * 10**9,
            "unverified timestamps",
        )
    results = json.loads((root / "results.json").read_bytes())
    require(set(results) == set(p["jobs"]), "missing jobs")
    rows = []
    for job, item in results.items():
        if item["status"] != "ok":
            require(item["status"] == "unsupported", "failed campaign")
            continue
        require(
            len(item["probes"]) == len(CANDIDATES)
            and item["selection"] == choose(item["probes"]),
            "invalid calibration",
        )
        chosen = {str(i) for i in item["selection"].values() if i is not None}
        require(set(item["series"]) == chosen, "missing operating point")
        for candidate, series in item["series"].items():
            require(
                set(series) == {str(n) for n in p["clients"]}, "missing concurrency"
            )
            for clients, s in series.items():
                for r in s["rounds"] + s["controls"]:
                    require(
                        0 <= r["recall"] <= 1
                        and r["qps"] > 0
                        and 0 < r["p50_us"] <= r["p95_us"] <= r["p99_us"],
                        "invalid metrics",
                    )
                rows.append(
                    dict(
                        job=job,
                        clients=int(clients),
                        ef=CANDIDATES[int(candidate)],
                        **summary(s["rounds"], s["controls"]),
                    )
                )
    require(rows, "no measurements")
    return rows
