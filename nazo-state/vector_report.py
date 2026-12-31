"""Scoring and public verification for the independent vector track."""

import gzip
import json
import math
import random
import re
import statistics as st

import attest
from measure import require
from suite import digest

TARGETS = (0.90, 0.95, 0.99)
CANDIDATES = (None, 16, 64, 256)
ROUNDS = 12
CONTROLS = (2, 8)
RESULT = "results.jsonl.gz"
LEGACY = "results.json.gz"


RETIRED = {"valkey", "garnet"}
BUILDS = "builds.zip"
RETAINED_SHA = "4fc51d399cb1ac7fd588041983aea82da7ff8927cee31f24e961a60da21cb7a8"


def retained(root):
    """Replay the retained original signatures, never sign a modified batch."""
    from pathlib import Path
    from tempfile import TemporaryDirectory
    from zipfile import ZipFile
    plan = json.loads((root/"plan.json").read_bytes())
    sha = digest(root/"plan.json")
    require(digest(root/BUILDS) == RETAINED_SHA, "unrecognized checkpoint archive")
    with ZipFile(root/BUILDS) as z, TemporaryDirectory() as temp:
        tmp = Path(temp)
        (tmp/"signer.pem").write_bytes((root/"signer.pem").read_bytes())
        def read(key):
            path = tmp/"build.json"
            path.write_bytes(z.read(key+".json"))
            path.with_suffix(".sig").write_bytes(z.read(key+".sig"))
            attest.verify_local(path)
            record = json.loads(path.read_bytes())
            require(record["plan"] == sha and record["key"] == key, "wrong build")
            return record["value"]

        for job in plan["order"]:
            if plan["jobs"][job][0] in RETIRED | {"nazo"}:
                continue
            base = read(job+"-build-0")
            if base["status"] == "ok":
                base.update(builds=[base["build"]], extra_probes=[])
                for epoch in (1, 2):
                    more = read(f"{job}-build-{epoch}")
                    require(more["api"] == base["api"] and more["series"].keys() == base["series"].keys(),
                            "inconsistent configuration")
                    base["builds"].append(more["build"])
                    base["extra_probes"].append(more["probes"])
                    for ef, series in base["series"].items():
                        for clients, samples in series.items():
                            for group in ("rounds","controls"):
                                samples[group].extend(more["series"][ef][clients][group])
            yield job, base


def records(root):
    """Limit evidence decoding to one server/tier at a time."""
    if (root / BUILDS).is_file():
        yield from retained(root)
    elif (root / RESULT).is_file():
        require(not (root / LEGACY).exists(), "ambiguous vector evidence")
        with gzip.open(root / RESULT, "rb") as stream:
            for line in stream:
                job, item = json.loads(line)
                yield job, item
    else:
        yield from json.loads(gzip.decompress((root / LEGACY).read_bytes())).items()


def evidence_files(root):
    names = FILES
    if (root / "SUBSET.json").exists():
        require(not (root / "COMPLETE.json").exists(), "ambiguous vector manifest")
        names = tuple(n.replace("COMPLETE.", "SUBSET.") for n in names)
    if (root / "readiness.json").is_file():
        return (*names, "readiness.json", "readiness.sig", "readiness.tsr")
    return names


def files(root):
    return (*evidence_files(root), BUILDS if (root/BUILDS).exists() else RESULT if (root / RESULT).is_file() else LEGACY)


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
    # Keep each build's four dependent rounds together.
    blocks = [samples[i : i + 4] for i in range(0, ROUNDS, 4)]
    boot = sorted(st.median(sum(rng.choices(blocks, k=3), [])) for _ in range(2000))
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
    out["min_recall"] = min(r["recall"] for r in rounds)
    out["targets"] = [t for t in TARGETS if min(r["recall"] for r in rounds) >= t]
    out["server_cores"] = st.median(r["server_cores"] for r in rounds)
    out["pss_mib"] = st.median(r["pss_kib"] for r in rounds) / 1024
    return out


def credit(want, hits, tie=None):
    if not tie:
        return len(set(want).intersection(hits))
    # A tied alternative can replace only a boundary neighbor, never a closer one.
    strict, alternatives = tie
    return len(set(want[:strict]).intersection(hits)) + min(
        len(want) - strict, len(set(alternatives).intersection(hits))
    )


def recall_at_k(expected, order, hits, ties):
    return st.mean(
        credit(expected[i], h, ties.get(str(i))) / len(expected[i])
        for i, h in zip(order, hits, strict=True)
    )


def audit_window(r, plan, clients, round_no=None):
    split = plan.get("calibration",128)
    indices = list(range(split)) if round_no is None else list(range(split, plan.get("query_count",512)))
    if round_no is not None:
        indices *= plan.get("repeats", 1)
        random.Random(2026 + round_no).shuffle(indices)
    groups = [indices[w::clients] for w in range(clients)]
    if round_no is not None and plan.get("partition"):
        cycles = r["cycles"]
        require(len(cycles)==clients and all(type(c) is int and c>0 for c in cycles)
                and len(set(cycles))==1 and len(r["latency_ns"])>=plan["min_queries"]
                and r["elapsed_ns"]>=plan["min_ns"] and all(b>a for a,b,_ in r["workers"]),
                "incomplete shared pass")
        groups = [g * cycles[0] for g in groups]
    elif round_no is not None and plan.get("min_ns"):
        cycles = r["cycles"]
        require(len(cycles)==clients and all(type(c) is int and c>0 for c in cycles)
                and sum(cycles)*len(indices)==len(r["latency_ns"])>=plan["min_queries"]
                and all(c*len(indices)*clients>=plan["min_queries"] for c in cycles)
                and all(b-a>=plan["min_ns"] for a,b,_ in r["workers"]), "short formal window")
        groups = [(indices[w:]+indices[:w])*c for w,c in enumerate(cycles)]
    order = [i for group in groups for i in group]
    require(
        order == r["query_order"] and len(r["workers"]) == clients,
        "query order changed",
    )
    require(len(order) == len(r["hits"]) == len(r["latency_ns"]), "missing query")
    times = sorted(r["latency_ns"])
    require(all(type(x) is int and x > 0 for x in times), "invalid latency")
    start = min(w[0] for w in r["workers"])
    end = max(w[1] for w in r["workers"])
    pos = 0
    for i, (a, b, c) in enumerate(r["workers"]):
        n = len(groups[i])
        require(
            0 <= c and sum(r["latency_ns"][pos : pos + n]) <= b - a, "bad worker clock"
        )
        pos += n
    busy = max(100 * c / (b - a) for a, b, c in r["workers"])
    require(
        r["client_busy"] == busy
        and r["limited"] == (busy > 95)
        and r["elapsed_ns"] == end - start
        and r["qps"] == len(times) * 1e9 / (end - start)
        and r["server_cores"] == r["server_cpu_ns"] / (end - start)
        and r["pss_kib"] > 0
        and r["server_cpu_ns"] >= 0,
        "invalid resource or time evidence",
    )
    for q in (50, 95, 99):
        require(
            r[f"p{q}_us"] == times[math.ceil(q * len(times) / 100) - 1] / 1000,
            "incorrect percentile",
        )
    for ids in r["hits"]:
        require(
            len(ids) == len(set(ids)) == len(plan["expected"][0])
            and all(type(i) is int and 0 <= i < plan["count"] for i in ids),
            "invalid neighbors",
        )
    recall = recall_at_k(plan["expected"], order, r["hits"], plan["ties"])
    require(recall == r["recall"], "incorrect recall")


def verify(root, formal=True, *, capability_only=False):
    plan = root / "plan.json"
    evidence_files(root)
    subset = (root / "SUBSET.json").exists()
    complete = root / ("SUBSET.json" if subset else "COMPLETE.json")
    if subset:
        # Only this independently sealed release may omit the four failed jobs.
        require(digest(complete) == "bf841029fbdd41fa895e810c59eaa70354409b65643fe8a74b71c4bddcda73fd",
                "unapproved subset")
    for f in (plan, complete):
        attest.verify_local(f)
    p = json.loads(plan.read_bytes())
    m = json.loads(complete.read_bytes())
    change = root / "readiness.json"
    require(change.is_file() == ("readiness" in m), "missing or unbound readiness amendment")
    if change.is_file():
        attest.verify_local(change)
        a = json.loads(change.read_bytes())
        require(m["readiness"] == digest(change) and a["plan"] == digest(plan)
                and a["seconds"] == 1800 and a["failures"]
                and set(a["failures"]) <= set(p["jobs"])
                and all(logs and all(re.fullmatch("[0-9a-f]{64}", h) for h in logs)
                        for logs in a["failures"].values())
                and set(a["driver"]) == set(p["driver"])
                and all(a["driver"][k] == sha or k in ("vector_run.py", "vector_report.py", "test_vectors.py")
                        for k, sha in p["driver"].items()), "invalid readiness amendment")
        if formal:
            require(m["start"] <= (attest.verify_time(change) + 1) * 1e9
                    and int(attest.verify_time(change)) * 1e9 <= m["end"], "invalid amendment time")
    current = p["protocol"] == "resp-vector-v3"
    if current:
        loader = p["loader"]
        require(
            loader["pipeline"] == 64
            and all(
                re.fullmatch(r"[0-9a-f]{64}", loader[name])
                for name in ("source", "binary")
            ),
            "invalid loader contract",
        )
    reduced = (root/BUILDS).is_file()
    if reduced:
        require(subset and current and not (root/RESULT).exists() and not (root/LEGACY).exists()
                and digest(root/BUILDS)==RETAINED_SHA, "invalid retained evidence")
    require(current == (reduced or (root / RESULT).is_file()), "unexpected evidence format")
    require(
        type(p["count"]) is int
        and p["count"] >= 10
        and type(p["dim"]) is int
        and p["dim"] > 0
        and re.fullmatch(r"[0-9a-f]{64}", p["dataset"])
        and (current or p["protocol"] == "resp-vector-v2")
        and p["signer"] == digest(root / "signer.pem")
        and m["plan"] == digest(plan)
        and (reduced or m["results"] == digest(root / (RESULT if current else LEGACY))),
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
    require(
        len(p["expected"]) == 512
        and all(
            len(set(x)) == len(x) == 10
            and all(type(i) is int and 0 <= i < p["count"] for i in x)
            for x in p["expected"]
        ),
        "invalid truth",
    )
    require(
        p["metric"] == "cosine"
        and p["k"] == 10
        and p["rounds"] == ROUNDS
        and p["stability_seconds"] == 300,
        "wrong protocol",
    )
    for key, (strict, alternatives) in p["ties"].items():
        require(
            key == str(int(key))
            and 0 <= int(key) < 512
            and type(strict) is int
            and 0 <= strict < 10
            and len(alternatives) == len(set(alternatives)) > 10 - strict
            and all(type(i) is int and 0 <= i < p["count"] for i in alternatives)
            and not set(p["expected"][int(key)][:strict]).intersection(alternatives)
            and set(p["expected"][int(key)][strict:]).issubset(alternatives),
            "invalid boundary ties",
        )
    import increments

    env = p["environment"]
    maximum = len(env["server"])
    require(
        maximum > 0
        and len(env["client"]) >= maximum
        and not set(env["server"]) & set(env["client"]),
        "invalid CPU pools",
    )
    require(
        p["clients"]
        == sorted(
            {
                1,
                min(4, len(env["client"])),
                min(16, len(env["client"])),
                min(32, len(env["client"])),
            }
        ),
        "changed concurrency",
    )
    require(
        p["jobs"]
        == {
            f"{n}-{name}": [name, n]
            for name in p["servers"]
            for n in increments.tiers(maximum)
        },
        "changed tier coverage",
    )
    require(
        len(p["order"]) == len(p["jobs"]) and set(p["order"]) == set(p["jobs"]),
        "invalid job order",
    )
    order = p["order"]
    if subset:
        omitted = {j for j in order if p["jobs"][j][0] == "nazo"}
        require(current and m["kind"] == "resp-vector-subset-v1"
                and omitted == set(m["excluded"]) == set(a["failures"])
                and len(omitted) == 4, "invalid subset")
        if reduced:
            omitted.update(j for j in order if p["jobs"][j][0] in RETIRED)
        order = [j for j in order if j not in omitted]
    rows, seen, apis = [], [], {}
    for job, item in records(root):
        require(job in p["jobs"] and job not in seen, "unexpected or duplicate job")
        seen.append(job)
        name = p["jobs"][job][0]
        api = item.get("api") if item["status"] == "ok" else None
        require(apis.setdefault(name, api) == api, "API changed between tiers")
        if item["status"] != "ok":
            require(item["status"] == "unsupported", "failed campaign")
            continue
        require(
            len(item["probes"]) == len(CANDIDATES)
            and item["selection"] == choose(item["probes"]),
            "invalid calibration",
        )
        require(
            p["repeats"] == 8
            and len(item["builds"]) == 3
            and item["builds"][0] == item["build"]
            and all(
                b["epoch"] == i
                and b["indexed"] == p["count"]
                and b["load_and_probe_ns"] >= b["insert_ns"] > 0
                for i, b in enumerate(item["builds"])
            ),
            "invalid rebuild schedule",
        )
        if current:
            require(
                len(item["extra_probes"]) == 2
                and all(
                    b["acknowledged"] == p["count"]
                    and b["sampled_peak_pss_kib"] >= b["pss_kib"] > 0
                    for b in item["builds"]
                ),
                "incomplete build evidence",
            )
        if p.get("readiness") == "source-readback-v1":
            n = p["count"]
            expected = sorted({0, n - 1, *range(0, n, max(1, n // 64))})
            for b in item["builds"]:
                require([row[0] for row in b["visibility"]] == expected and all(
                    type(hit) is int and 0 <= hit < n and -1.000001 <= score <= 1.000001
                    for _, hit, score in b["visibility"]
                ), "invalid visibility samples")
        for probes in (item["probes"], *item.get("extra_probes", [])):
            require(len(probes) == len(CANDIDATES), "incomplete EF calibration")
            for i, probe in enumerate(probes):
                require(
                    bool(probe.get("unsupported"))
                    == bool(item["probes"][i].get("unsupported")),
                    "EF support changed between builds",
                )
                if probe.get("unsupported"):
                    require(i > 0 and probe["recall"] == -1, "invalid probe")
                else:
                    audit_window(probe, p, 1)
        require(
            item["api"] in ("vsim", "idx", "ft")
            and item["build"]["load_and_probe_ns"] >= item["build"]["insert_ns"] > 0
            and min(item["build"]["sampled_peak_pss_kib"], item["build"]["pss_kib"])
            > 0,
            "invalid build",
        )
        if p["jobs"][job][1] == len(p["environment"]["server"]):
            blocks = item["stability"]["blocks"]
            require(
                sum(b["seconds"] for b in blocks) >= 299
                and all(
                    b["count"] > 0 and 0 <= b["recall"] <= 1 and b["p99_us"] > 0
                    for b in blocks
                ),
                "invalid stability",
            )
            if item["recovery"]["status"] == "passed":
                require(
                    item["recovery"]["confirmation"]
                    in ("config", "launch+recovery", "info")
                    and item["recovery"]["restart_and_verify_ns"] > 0,
                    "missing recovery evidence",
                )
            require(
                item["recovery"]["status"] in ("passed", "unsupported"),
                "invalid recovery",
            )
        chosen = {
            str(i) for i, r in enumerate(item["probes"]) if not r.get("unsupported")
        }
        require(chosen and set(item["series"]) == chosen, "missing operating point")
        for candidate, series in item["series"].items():
            require(
                set(series) == {str(n) for n in p["clients"]}, "missing concurrency"
            )
            for clients, s in series.items():
                for rno, record in enumerate(s["rounds"]):
                    audit_window(record, p, int(clients), rno)
                for rno, record in zip(CONTROLS, s["controls"], strict=True):
                    audit_window(record, p, int(clients), rno)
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
    require(set(seen) == set(order), "missing jobs")
    if current:
        require(seen == order, "wrong execution order")
    if capability_only:
        require(seen and not rows and all(api is None for api in apis.values()), "unexpected measurements")
    else:
        require(rows, "no measurements")
    # Compare only like-for-like concurrency steps for the same build series.
    previous = {}
    for row in sorted(rows, key=lambda r: r["clients"]):
        key = row["job"], row["ef"]
        prior = previous.get(key)
        row["scale"] = row["qps"][0] / prior if prior else None
        previous[key] = row["qps"][0]
    return rows


FILES = (
    "plan.json",
    "plan.sig",
    "plan.tsr",
    "signer.pem",
    "COMPLETE.json",
    "COMPLETE.sig",
    "COMPLETE.tsr",
    "tsa.pem",
    "tsa.crt",
)


def publish_parts(src, dst, size=48 * 1024 * 1024):
    """Keep signed gzip bytes intact across Git-sized files."""
    import shutil

    require(size > 0 and not dst.exists(), "invalid evidence destination")
    verify(src)
    dst.mkdir(parents=True)
    for name in evidence_files(src):
        shutil.copyfile(src / name, dst / name)
    with (src / RESULT).open("rb") as stream:
        number = 0
        while chunk := stream.read(size):
            (dst / f"{RESULT}.part{number:04d}").write_bytes(chunk)
            number += 1


def restore_parts(src, dst, filename=RESULT):
    import shutil

    parts = sorted(src.glob(filename + ".part*"))
    require(parts and not (src / filename).exists() and not (src / LEGACY).exists(),
            "ambiguous or absent split results")
    with (dst / filename).open("xb") as output:
        for i, part in enumerate(parts):
            require(part.name == f"{filename}.part{i:04d}" and not part.is_symlink()
                    and part.is_file() and part.stat().st_size, "invalid result part")
            with part.open("rb") as stream:
                shutil.copyfileobj(stream, output)


def stage(src, dst):
    """Export only signed public files, never the resume key or server logs."""
    import shutil
    from pathlib import Path
    from tempfile import TemporaryDirectory

    require(not dst.exists(), "refusing to replace existing evidence")
    dst.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=dst.parent) as temp:
        tmp = Path(temp) / "vector"
        tmp.mkdir()
        filename = BUILDS if (src/(BUILDS+".part0000")).exists() else RESULT
        split = any(src.glob(filename + ".part*"))
        if filename == BUILDS:
            require(not any(src.glob(RESULT+"*")), "mixed vector sources")
        for name in (evidence_files(src) if split else files(src)):
            require(not (src / name).is_symlink(), "unexpected link")
            shutil.copyfile(src / name, tmp / name)
        if split:
            restore_parts(src, tmp, filename)
        rows = verify(tmp)
        tmp.rename(dst)
    return rows


def compatible(original, plan):
    fields = ("protocol","dataset","dim","count","metric","expected","ties","k","rounds",
              "clients","repeats","stability_seconds","readiness","formal")
    if "sources" in original:
        fields += ("epochs","sources","ef_grid","target","min_ns","min_queries","mix","filter_stride")
    require(all(original[k] == plan[k] for k in fields)
            and all(original["environment"][k] == plan["environment"][k]
                    for k in ("cpu","server","client","physical","kernel","filesystem")),
            "incompatible vector comparison")


VECTOR_PINS = {"024":"56316f314313ccc4e00d8d55be52b21b1abea6942ca48788872c9f7374971cac",
               "023":"00b158df26d006cec60c5d1088b4627aa05752fdb3442408fdd0fc5ea15bb8a1",
               "022":"c5f778f712c8447d2898b7808952a2501c54ee8d628d7da280a9fee753b41d3e"}


def render(src, out):
    from html import escape

    def bi(zh, en):
        return f'<span data-en="{escape(en, quote=True)}">{escape(zh)}</span>'

    heading = '<section data-page="vectors"><h2>' + bi("向量检索", "Vector retrieval") + "</h2>"
    body = ""
    body += (
        "<p>GloVe · "
        + bi(
            "按相同核数和并发比较 Recall@10、QPS 与 P99。每项独立建索引 3 次，每次 4 轮，另做两次 A/A 对照。每轮 384 条留出查询各重复 8 次。",
            "Compare Recall@10, QPS and P99 at equal core and concurrency budgets. Each point uses three fresh builds of four rounds and two A/A controls. Each round repeats 384 held-out queries eight times.",
        )
        + "</p>"
    )
    pipelined = True
    supplement = {}
    if not (src / "vector").exists():
        body = heading + body + (
            '<article class="seal"><h3>'
            + bi("暂无已核验的向量测试结果", "No verified vector measurements yet")
            + "</h3><p>"
            + bi(
                "向量结果单独展示，不计入键值负载的综合前沿。",
                "Vector results are separate from the key-value composite.",
            )
            + "</p></article>"
        )
    else:
        dst = out / "vector"
        rows = stage(src / "vector", dst)
        plan = json.loads((dst / "plan.json").read_bytes())
        reduced = (dst/BUILDS).exists()
        releases = {}
        for suffix, pin in VECTOR_PINS.items():
            folder = "vector"+suffix
            present = (src/folder).exists()
            require(present == (src/f"arxiv{suffix}.zip").exists() == (out/("retest"+suffix)).exists(),
                    "incomplete vector release evidence")
            if not present:
                continue
            new = out/folder
            added = stage(src/folder, new)
            release = json.loads((new/"plan.json").read_bytes())
            compatible(plan, release)
            engine = json.loads((out/("retest"+suffix)/"plan.json").read_bytes())["engines"]["nazo"]
            require(digest(new/"COMPLETE.json")==pin
                    and release["servers"]["nazo"]["binary"]==engine["sha256"]
                    and all(plan["jobs"][job]==spec for job,spec in release["jobs"].items()),
                    "unexpected GloVe retest")
            releases["nazo"+suffix] = (new,release,engine["version"].lstrip("v"))
            rows.extend(dict(row,name="nazo"+suffix,cpu=release["jobs"][row["job"]][1]) for row in added)
        if (dst / "SUBSET.json").exists():
            seal = json.loads((dst / "SUBSET.json").read_bytes())
            body += "<article class='seal'><h3>" + bi(
                "GloVe · 原始批次", "GloVe · original batch"
            ) + "</h3><p>" + bi(
                "KeyDB 在本次配置下不支持所测向量接口。原计划中的 nazo-state 0.2.0 在四档核数下均超过索引内存预算，未计分。",
                "KeyDB did not support the tested vector API in this configuration. The eighth service, nazo-state 0.2.0, exceeded its index memory budget at all four CPU tiers and has no score."
            ) + "</p><p>" + " · ".join(
                escape(k + " " + v) for k, v in seal["versions"].items() if k != "nazo" and not (reduced and k in RETIRED)
            ) + "</p><p>" + bi(
                "SUBSET 时间戳对应七库结果封存时间。", "The SUBSET timestamp dates the sealing of these seven results."
            ) + "</p></article>"
        if reduced:
            body += "<p>" + bi(
                "Valkey 和 Garnet 在本轮向量建索引中表现不佳，耗时过长，已停止向量评测并移除历史向量成绩。此决定仅涉及向量性能。保留项目按原始独立签名核验，原批次时间戳对应完整批次，非筛选后的文件。",
                "Valkey and Garnet were discontinued for poor vector index build performance and excessive build time. Their historical vector scores were removed. Other tracks are unchanged. Retained builds use their original signatures. Batch timestamps cover the original batches, not the filtered files."
            ) + "</p>"
        if {"nazo023","nazo024"}.intersection(releases):
            versions = " / ".join("0.2."+v[-1] for v in ("nazo023","nazo024") if v in releases)
            body += '<article class="seal"><h3>nazo-state ' + versions + '</h3><p>' + bi(
                "GloVe 的 1 核和 4 核在读取索引总量时超时。补测仅延长就绪等待时间，8 核和 12 核沿用已签名的结果。查询窗口和召回率门槛不变。",
                "GloVe index counts timed out at 1 and 4 cores. Only the readiness wait was extended for those retries. Signed 8- and 12-core results, query windows and recall thresholds were retained."
            ) + '</p></article>'
        if "nazo022" in releases:
            body += '<article class="seal"><h3>nazo-state 0.2.2</h3><p>' + bi(
                "与原批次使用同规格独立实例。GloVe 的 1 核和 4 核在读取索引总量时超时，补测仅延长索引就绪等待，保留 8 核和 12 核结果。",
                "Measured on a matching independent instance. After GloVe index-count timeouts at 1 and 4 cores, only the readiness wait was extended. The 8- and 12-core results were retained."
            ) + '</p></article>'
        pipelined = plan["protocol"] == "resp-vector-v3"
        body += f"<p>{plan['count']:,} × {plan['dim']} · FP32 · Cosine · SHA-256</p><code>{plan['dataset']}</code>"
        import csv
        import shutil
        from pathlib import Path

        resources = []
        unsupported = set()
        def series():
            for job, item in records(dst):
                yield *plan["jobs"][job], item
            for db,(new,release,_) in releases.items():
                for job, item in records(new):
                    yield db, release["jobs"][job][1], item
        for name, cpu, item in series():
            if item["status"] == "unsupported":
                unsupported.add(name)
                continue
            builds = item["builds"]
            entry = dict(name=name, cpu=cpu, api=item["api"],
                         inserts=st.median(plan["count"] * 1e9 / b["insert_ns"] for b in builds),
                         seconds=st.median(b["load_and_probe_ns"] for b in builds) / 1e9,
                         memory=st.median(b["pss_kib"] for b in builds) / 1024,
                         peak=max(b["sampled_peak_pss_kib"] for b in builds) / 1024)
            if "stability" in item:
                blocks = item["stability"]["blocks"]
                entry.update(blocks=blocks, ef=item["stability"].get("ef"),
                             avg_recall=sum(b["recall"] * b["count"] for b in blocks) / sum(b["count"] for b in blocks),
                             worst_p99=max(b["p99_us"] for b in blocks),
                             sustained=sum(x["count"] for x in blocks) / sum(x["seconds"] for x in blocks),
                             recovery=item["recovery"]["status"],
                             restart=item["recovery"].get("restart_and_verify_ns", 0) / 1e9 or None)
            resources.append(entry)
        if unsupported and not (dst / "SUBSET.json").exists():
            body += "<p>" + bi("不支持 · ", "Unsupported · ") + escape(", ".join(sorted(unsupported))) + "</p>"
        for row in rows:
            if row.get("name") not in releases:
                row["name"], row["cpu"] = plan["jobs"][row["job"]]
        with (out / "vectors.csv").open("w", newline="", encoding="utf8") as stream:
            writer = csv.writer(stream)
            metrics = ("qps", "recall", "p50_us", "p95_us", "p99_us")
            extra = ("min_recall", "server_cores", "pss_mib", "client_busy", "aa_qps", "aa_p99_us", "scale")
            writer.writerow(["service", "cpu", "clients", "ef", "highest_target_met",
                             *(m + suffix for m in metrics for suffix in ("", "_low", "_high")), *extra])
            for r in rows:
                writer.writerow([r["name"], r["cpu"], r["clients"], r["ef"] or "default",
                                 max(r["targets"], default=""), *(n for m in metrics for n in r[m]),
                                 *(r[k] for k in extra)])
        shutil.copyfile(Path(__file__).with_name("vectors.js"), out / "vectors.js")
        import vector_bundle
        if vector_bundle.present(src):
            supplement["arxiv"] = vector_bundle.stage(src, out)
        if vector_bundle.HIGH and (src/"high-recall.zip").exists():
            supplement["high"] = vector_bundle.stage_high(src, out)
        intro = body
        body = Path(__file__).with_name("vectors.html").read_text(encoding="utf8")
        body += '<script type="application/json">' + json.dumps(
            dict(rows=rows, resources=resources, count=plan["count"], dim=plan["dim"], **supplement),
            allow_nan=False, separators=(",", ":")
        ).replace("<", r"\u003c") + "</script>"
        body += "<details><summary>" + bi("测试范围与数据集", "Coverage and dataset") + "</summary>" + intro + "</details>"
        body += (
            "<details><summary>"
            + bi("签名与时间戳证据", "Signed evidence")
            + "</summary>"
            + (" ".join(f'<a download href="{file}">{file} ↓</a>' for file in vector_bundle.HIGH)
               + "<br>" if "high" in supplement else "")
            + "".join(" ".join(f'<a download href="high{k}/{file}">0.2.{k[-1]} · {file} ↓</a>' for file in pins)
                      + "<br>" for k,pins in vector_bundle.HIGH_RELEASES.items() if (out/("high"+k)).exists())
            + ('<a download href="arxiv768.zip">arXiv 768 ZIP ↓</a> ' if supplement else "")
            + "".join(f'<a download href="vector/{f}">{f}</a> ' for f in files(dst))
            + "".join(f'<h4>nazo-state {version}</h4><a download href="arxiv{db[4:]}.zip">arXiv 768 ZIP ↓</a> '
                      + "".join(f'<a download href="{new.name}/{f}">{f}</a> ' for f in files(new))
                      for db,(new,_,version) in releases.items())
            + "</details>"
        )
    if supplement:
        if "min_ns" in supplement["arxiv"]["rows"][0]:
            body += "<p>" + bi(
                "arXiv 正式窗口和 A/A 对照均至少持续 3 秒且完成至少 3,072 次查询。每个只读连接重复完整的 384 条查询。混合负载按 380 次查询和 20 次更新循环，更新不计入查询门槛。表中最小值覆盖 12 轮和两次对照，性能中位数只取正式轮次。",
                "Every arXiv measurement and A/A control lasts at least 3 seconds and executes at least 3,072 queries. Each read client repeats complete 384-query passes. Mixed cycles contain 380 queries and 20 writes. Writes do not count toward the query floor. Minima cover all 14 windows. Performance medians exclude controls."
            ) + "</p>"
        body += "<h3>arXiv · InstructorXL</h3><p>" + bi(
            "独立实例与原测试同规格。12 个物理核心用于服务，另 12 个用于客户端。两个数据集单独展示。KeyDB 未提供所测向量接口。",
            "Independent instance of the same specification. 12 physical cores each for the server and client. Datasets are shown separately. KeyDB lacked the tested API."
        ) + "</p><p>" + bi(
            "50,000 条标题向量，独立分片提供 128 条校准查询和 384 条评测查询。默认 Top-10、Top-100 和 10% 过滤分开比较。首次构建校准 EF，达到 95% 即停止，否则取观测召回率最高的配置。三次构建各四轮，另有两轮 A/A。",
            "50,000 title vectors. A separate shard provides 128 calibration and 384 evaluation queries. Top-10, Top-100 and 10% filtering are separate. EF calibration on build one stops at 95% or uses the best observed recall. Four rounds per build plus two A/A controls overall."
        ) + '</p><p><a href="https://huggingface.co/datasets/Qdrant/arxiv-titles-instructorxl-embeddings/tree/e68a591508e5b5971fff2c272bbd772cd6f6395b">Qdrant · arXiv titles ↗</a></p>'
    body += (
        "<h3>"
        + bi("GloVe · 如何测量", "GloVe · Method")
        + "</h3><p>"
        + bi(
            "使用 FP32 向量及余弦相似度，以穷举结果为参照。128 条校准查询与 384 条评测查询互不重叠。默认值与 EF 16、64、256 中所有支持的设置都要测量。筛选依据是 12 轮中最低的召回率。",
            "FP32 cosine with exhaustive ground truth. The 128 calibration queries and 384 evaluation queries are disjoint. Measure the default and every supported EF setting (16, 64, 256). The recall filter uses the lowest recall across all 12 rounds.",
        )
        + "</p>"
    )
    if pipelined:
        body += (
            "<p>"
            + bi(
                "仅写入使用流水线。单连接按原顺序每批最多写入 64 条，逐条核对新增回复。查询时每条连接只允许一个在途请求。第 3、9 轮以相同顺序做 A/A 复测，复测不计入 12 轮统计。",
                "Only inserts use a pipeline. One connection sends up to 64 records in dataset order and checks every insertion reply. Each query connection has one outstanding request. A/A repeats follow rounds 3 and 9 in the same order and stay outside the 12-round summary.",
            )
            + "</p>"
        )
    body += (
        "<p>"
        + bi(
            "建索引耗时取三次中位数，包含写入、索引总量核对和抽样可见性检查。最高核数档另测 5 分钟持续查询。恢复试验模拟进程终止，不模拟断电。",
            "Median build time across three runs includes insertion, index cardinality checks and sampled visibility checks. Five-minute sustained queries run at the largest CPU tier. Recovery tests process termination, not power loss.",
        )
        + "</p></section>"
    )
    (out / "vectors.html").write_text(body, encoding="utf8")
