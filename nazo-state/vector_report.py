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


def records(root):
    """Limit evidence decoding to one server/tier at a time."""
    if (root / RESULT).is_file():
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
    return (*evidence_files(root), RESULT if (root / RESULT).is_file() else LEGACY)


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
    indices = list(range(128)) if round_no is None else list(range(128, 512))
    if round_no is not None:
        indices *= plan.get("repeats", 1)
        random.Random(2026 + round_no).shuffle(indices)
    order = [i for worker in range(clients) for i in indices[worker::clients]]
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
        n = len(indices[i::clients])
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
            len(ids) == len(set(ids)) == 10
            and all(type(i) is int and 0 <= i < plan["count"] for i in ids),
            "invalid neighbors",
        )
    recall = recall_at_k(plan["expected"], order, r["hits"], plan["ties"])
    require(recall == r["recall"], "incorrect recall")


def verify(root, formal=True):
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
    require(current == (root / RESULT).is_file(), "unexpected evidence format")
    require(
        type(p["count"]) is int
        and p["count"] >= 10
        and type(p["dim"]) is int
        and p["dim"] > 0
        and re.fullmatch(r"[0-9a-f]{64}", p["dataset"])
        and (current or p["protocol"] == "resp-vector-v2")
        and p["signer"] == digest(root / "signer.pem")
        and m["plan"] == digest(plan)
        and m["results"] == digest(root / (RESULT if current else LEGACY)),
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


def restore_parts(src, dst):
    import shutil

    parts = sorted(src.glob(RESULT + ".part*"))
    require(parts and not (src / RESULT).exists() and not (src / LEGACY).exists(),
            "ambiguous or absent split results")
    with (dst / RESULT).open("xb") as output:
        for i, part in enumerate(parts):
            require(part.name == f"{RESULT}.part{i:04d}" and not part.is_symlink()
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
        split = any(src.glob(RESULT + ".part*"))
        for name in (evidence_files(src) if split else files(src)):
            require(not (src / name).is_symlink(), "unexpected link")
            shutil.copyfile(src / name, tmp / name)
        if split:
            restore_parts(src, tmp)
        rows = verify(tmp)
        tmp.rename(dst)
    return rows


def render(src, out):
    from html import escape

    def bi(zh, en):
        return f'<span data-en="{escape(en, quote=True)}">{escape(zh)}</span>'

    body = (
        '<section data-page="vectors"><h2>'
        + bi("向量检索", "Vector retrieval")
        + "</h2>"
    )
    body += (
        "<p>"
        + bi(
            "按相同核数和并发比较 Recall@10、QPS 与 P99。每项独立建索引 3 次，每次 4 轮，另做两次 A/A 对照。每轮 384 条留出查询各重复 8 次。",
            "Compare Recall@10, QPS and P99 at equal core and concurrency budgets. Each point uses three fresh builds of four rounds and two A/A controls. Each round repeats 384 held-out queries eight times.",
        )
        + "</p>"
    )
    pipelined = True
    if not (src / "vector").exists():
        body += (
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
        if (dst / "SUBSET.json").exists():
            seal = json.loads((dst / "SUBSET.json").read_bytes())
            body += "<article class='seal'><h3>" + bi(
                "七库结果 · 六库完成测量", "Seven services · six measured"
            ) + "</h3><p>" + bi(
                "KeyDB 在本次配置下不支持所测向量接口。原计划中的 nazo-state 0.2.0 在四档核数下均超过索引内存预算，未计分。延长索引就绪等待时间的修订仅适用于它。",
                "KeyDB did not support the tested vector API in this configuration. The eighth service, nazo-state 0.2.0, exceeded its index memory budget at all four CPU tiers and has no score. Only its readiness timeout was extended."
            ) + "</p><p>" + " · ".join(
                escape(k + " " + v) for k, v in seal["versions"].items() if k != "nazo"
            ) + "</p><p>" + bi(
                "SUBSET 时间戳对应七库结果封存时间。", "The SUBSET timestamp dates the sealing of these seven results."
            ) + "</p></article>"
        pipelined = plan["protocol"] == "resp-vector-v3"
        body += f"<p>{plan['count']:,} × {plan['dim']} · FP32 · Cosine · SHA-256</p><code>{plan['dataset']}</code>"
        for cores in sorted({v[1] for v in plan["jobs"].values()}):
            for clients in plan["clients"]:
                group = [
                    r
                    for r in rows
                    if plan["jobs"][r["job"]][1] == cores and r["clients"] == clients
                ]
                if not group:
                    continue
                body += (
                    f"<details><summary>{cores} CPU · {clients} "
                    + bi("连接", "clients")
                    + "</summary>"
                )
                body += (
                    "<p>"
                    + bi(
                        "横轴为召回率，纵轴为每秒查询数。绿色表示观测前沿。",
                        "Recall on X, QPS on Y. Green marks the observed frontier.",
                    )
                    + "</p>"
                )
                for threshold in TARGETS:
                    body += f"<h4>Recall@10 ≥ {threshold:.0%}</h4>"
                    eligible = [r for r in group if threshold in r["targets"]]
                    if not eligible:
                        body += bi(
                            "没有达到该召回率的测量点", "No qualifying measurements"
                        )
                    for r in eligible:
                        body += f"<p>{escape(r['job'])} · EF {r['ef'] or 'default'} · {r['qps'][0]:,.0f} QPS · P99 {r['p99_us'][0]:,.1f} µs</p>"
                peak = max(r["qps"][0] for r in group)
                lo = max(0, min(r["recall"][0] for r in group) - 0.01)
                body += f'<svg viewBox="0 0 660 250" role="img" aria-label="Recall@10 × QPS"><path d="M80 20V220H636" stroke="currentColor" fill="none"/><text x="2" y="24">{peak:,.0f}</text><text x="70" y="242">{lo:.1%}</text><text x="600" y="242">100%</text>'
                for r in group:
                    x, y = r["recall"][0], r["qps"][0]
                    front = not any(
                        s["qps"][0] >= y
                        and s["recall"][0] >= x
                        and (s["qps"][0] > y or s["recall"][0] > x)
                        for s in group
                    )
                    color = "#087358" if front else "#899aa0"
                    body += f'<circle cx="{80 + 550 * (x - lo) / (1 - lo)}" cy="{220 - 200 * y / peak}" r="6" fill="{color}"><title>{escape(r["job"])} EF {r["ef"] or "default"} · {x:.3%} · {y:,.0f} QPS</title></circle>'
                body += (
                    '</svg><div class="wrap"><table><thead><tr><th>'
                    + bi("服务", "Service")
                    + "</th><th>EF</th><th>Recall@10</th><th>≥ Recall</th><th>CPU / PSS MiB</th><th>QPS · 95% CI</th><th>P50 / P95 / P99 µs</th><th>A/A QPS / P99 %</th><th>"
                    + bi(
                        "客户端繁忙度 · 相对上档吞吐", "Client busy · QPS vs prior tier"
                    )
                    + "</th></tr></thead><tbody>"
                )
                for r in group:
                    scale = f"{r['scale']:.2f}×" if r["scale"] else "—"
                    q, a, b = r["qps"]
                    target = f"{max(r['targets']):.0%}" if r["targets"] else "—"
                    body += f"<tr><th>{escape(r['job'])}</th><td>{r['ef'] or 'default'}</td><td>{r['recall'][0]:.3%}</td><td>{target}</td><td>{r['server_cores']:.2f} / {r['pss_mib']:.1f}</td><td>{q:,.0f} [{a:,.0f}, {b:,.0f}]</td><td>{r['p50_us'][0]:,.1f} / {r['p95_us'][0]:,.1f} / {r['p99_us'][0]:,.1f}</td><td>{r['aa_qps']:.2f} / {r['aa_p99_us']:.2f}</td><td>{r['client_busy']:.1f}% · {scale}</td></tr>"
                body += "</tbody></table></div></details>"
        body += (
            "<h3>"
            + bi("索引、持续查询与恢复", "Index, sustained queries and recovery")
            + "</h3>"
        )
        for name, item in records(dst):
            body += "<p>" + escape(name) + " · "
            if item["status"] == "unsupported":
                body += bi("不支持", "Unsupported")
            else:
                builds = item["builds"]
                seconds = st.median(b["load_and_probe_ns"] for b in builds) / 1e9
                pss = st.median(b["pss_kib"] for b in builds) / 1024
                peak = max(b["sampled_peak_pss_kib"] for b in builds) / 1024
                body += f"{escape(item['api'])} · {seconds:.2f} s · PSS {pss:.1f} MiB · peak {peak:.1f} MiB"
                if "stability" in item:
                    blocks = item["stability"]["blocks"]
                    body += (
                        f" · 300 s · {sum(x['count'] for x in blocks) / sum(x['seconds'] for x in blocks):,.0f} QPS · SIGKILL "
                        + escape(item["recovery"]["status"])
                    )
            body += "</p>"
        body += (
            "<details><summary>"
            + bi("签名与时间戳证据", "Signed evidence")
            + "</summary>"
            + "".join(f'<a download href="vector/{f}">{f}</a> ' for f in files(dst))
            + "</details>"
        )
    body += (
        "<h3>"
        + bi("如何测量", "Method")
        + "</h3><p>"
        + bi(
            "使用 FP32 向量及余弦相似度，以穷举结果为参照。128 条校准查询与 384 条评测查询互不重叠。默认值与 EF 16、64、256 中所有支持的设置都要测量。只有 12 轮召回率都达到相应阈值，结果才进入对应的 90%、95% 或 99% 视图。",
            "FP32 cosine with exhaustive ground truth. The 128 calibration queries and 384 evaluation queries are disjoint. Measure the default and every supported EF setting (16, 64, 256). Each 90%, 95% or 99% view requires that recall threshold in all 12 rounds.",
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
