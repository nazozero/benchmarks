"""Publish the isolated 0.2.0 measurements without replacing the original cohort."""
from html import escape
import shutil

import increments
from measure import require
from suite import digest


def bi(zh, en):
    return f'<span data-en="{escape(en)}">{escape(zh)}</span>'


def render(src, out):
    dst = out / "retest"
    dst.mkdir()
    for name in increments.PROOFS:
        require(not (src / name).is_symlink(), "unexpected evidence link")
        shutil.copyfile(src / name, dst / name)
    plan, records = increments.verify_batch(dst)
    rows = increments.merge(plan, records)
    engine = plan["engines"]["nazo"]
    require(
        list(plan["engines"]) == ["nazo"]
        and engine["version"] == "v0.2.0"
        and engine["sha256"] == "f4c87cde89c6b808262859bc5aad77a0879e83c7b90dbb1aea53eeb20a9c71a8"
        and plan["tool"]["fleet.py"] == "fc2a80645aae41fddb286502c97f6bc910abf40ea62ca1ae65cfde00eb8e3f80"
        and len(rows) == 44,
        "unexpected retest plan",
    )
    body = '<section data-page="retest"><h2>nazo-state · v0.2.0</h2><p>'
    body += bi("官方二进制 · 12 轮中位数 · 每项另做 2 次 A/A。此次独立复测使用重新构建的客户端，原八库对比保留原版本。",
               "Official binary · medians of 12 rounds plus two A/A repeats per case. This independent run uses rebuilt clients. The original comparison retains its original versions.")
    env = plan["environment"]
    body += f'</p><p>{escape(env["cpu"])} · {len(env["server"])} + {len(env["client"])} vCPU · {env["ram_mib"]/1024:.1f} GiB · {escape(env["kernel"])}</p>'
    for mode in ("memory", "everysec", "always"):
        info = plan["_results"][mode]
        require(info["status"] == "ok", "incomplete retest")
        label = bi("内存", "Memory") if mode == "memory" else mode
        if mode == "everysec":
            label += " · ack-after-write no"
        body += f'<details open><summary>{label}</summary>'
        stability = info["stability"]
        body += '<p>' + bi("5 分钟持续负载", "5-minute sustained load")
        body += f' · {stability["ops_s"]:,.0f} ops/s · P99 {stability["p99_us"]:,.1f} µs</p>'
        if mode != "memory":
            rec = info["recovery"]
            body += '<p>' + bi("崩溃恢复", "Crash recovery") + f' · {rec["restart_ns"]/1e6:.1f} ms · '
            body += bi(f'已确认 {rec["ack"]}，缺失 {rec["missing"]}，损坏 {rec["corrupt"]}',
                       f'{rec["ack"]} acknowledged, {rec["missing"]} missing, {rec["corrupt"]} corrupt') + '</p>'
        body += '<div class="wrap"><table><thead><tr><th>' + bi("负载", "Workload")
        body += '</th><th>ops/s</th><th>P50 µs</th><th>P99 µs</th><th>CPU ' + bi("等效核", "cores")
        body += '</th><th>PSS MiB</th><th>A/A ops/s Δ %</th><th>A/A P99 Δ %</th></tr></thead><tbody>'
        cases = {r["case"]: r for r in rows} if mode == "memory" else info["cases"]
        for name, r in cases.items():
            body += f'<tr><td>{escape(name)}</td><td>{r["ops_s"]:,.0f}</td>'
            for key in ("p50_us","p99_us","cpu_cores","Pss","aa_ops_s_pct","aa_p99_us_pct"):
                body += f'<td>{r[key]:,.2f}</td>'
            body += '</tr>'
        body += '</tbody></table></div></details>'
    body += '<h3>' + bi("签名与时间戳证据", "Signatures and timestamps") + '</h3>'
    body += '<code>' + digest(dst / "COMPLETE.json") + '</code><p>'
    body += " · ".join(f'<a download href="retest/{name}">{name}</a>' for name in increments.PROOFS)
    (out / "retest.html").write_text(body + '</p></section>', encoding="utf8")
