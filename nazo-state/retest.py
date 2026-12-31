"""Compare signed releases on matching workloads without replacing earlier results."""
from html import escape
import shutil

import increments
from measure import require
from suite import digest


def bi(zh, en):
    return f'<span data-en="{escape(en)}">{escape(zh)}</span>'


RELEASES = {
    "retest024": ("nazo024", "v0.2.4", "0751c91b4a5e3ce544a83d7c2b403376ea904aba0008aa13d974c282d9df0439",
                  "0f7cf33fd554d0c386c3a9326b2c66df1385f84defd82eccf2c85157f9a80dd1"),
    "retest023": ("nazo023", "v0.2.3", "fd85865405655e3bf3b09933ca396e6f8456309fd12794d7b991ff1d4de90576",
                  "9a71aaf5827a321b238919385975ff3ea356190306a7fa84f039794ab5085412"),
    "retest": ("nazo020", "v0.2.0", "fc2a80645aae41fddb286502c97f6bc910abf40ea62ca1ae65cfde00eb8e3f80",
               "0a5289fc9aa1458b631eb2a11ed3167c625d45345421aeb735c0713932102997"),
    "retest022": ("nazo022", "v0.2.2", "7277b18e54804799579cf668d27ed3fa8a482855cc37e77253e9bdef0795bde2",
                  "c99b34bf9debda4af7f1906d728170cd6bbf69ac98ffd2bcc059f4bd672e650b"),
}


def include(src, out, original, rows):
    import fleet
    key, version, driver, seal = RELEASES[src.name]
    dst = out / src.name
    dst.mkdir()
    for name in increments.PROOFS:
        require(not (src / name).is_symlink(), "unexpected evidence link")
        shutil.copyfile(src / name, dst / name)
    plan, records = increments.verify_batch(dst)
    added = increments.merge(plan, records)
    engine = plan["engines"]["nazo"]
    require(
        list(plan["engines"]) == ["nazo"]
        and engine["version"] == version == fleet.NATIVE_WAL.get(engine["sha256"])
        and plan["tool"]["fleet.py"] == driver
        and len(added) == 44,
        "unexpected retest plan",
    )
    require(digest(dst / "COMPLETE.json") == seal, "unknown release evidence")
    require(original["engines"]["nazo"]["version"] == "v0.1.2"
            and all(original[k] == plan[k] for k in ("cases", "core_groups", "l3_domains", "controls"))
            and all(original["environment"][k] == plan["environment"][k]
                    for k in ("cpu", "server", "client", "physical", "kernel", "filesystem"))
            and all(original["fleet"][k] == plan["fleet"][k] for k in ("devices", "rust", "policy")),
            "incompatible version comparison")
    rows.extend(dict(row, db=key) for row in added)
    data = dict(version=version, baseline=plan["fleet"]["baseline"], modes=plan["_results"], stages=plan["_stages"])
    if key == "nazo023":
        import followup
        data["original_everysec"] = data["modes"]["everysec"]
        data["modes"] = dict(data["modes"], everysec=followup.release(src.parent/"ack023",out/"ack023",dst))
    return data


def describe(resp):
    from pages import replace
    text = bi("各版 nazo-state 使用同规格独立实例、相同核数和负载。复测重新构建了客户端。everysec 统一比较 ack-after-write no，0.1.2 和 0.2.3 的 yes 主测保留在专项对照中。",
              "All nazo-state releases used matching instances, CPU allocations and workloads. Clients were rebuilt for retests. Everysec uses ack-after-write no throughout. The original 0.1.2 and 0.2.3 yes runs remain in the ACK comparison.")
    replace(resp / "methods.html", "</section>", "<p>" + text + "</p></section>")
    cards = []
    for folder, (_, version, _, seal) in RELEASES.items():
        if (resp / folder).exists():
            links = " · ".join(f'<a download href="{folder}/{name}">{name}</a>' for name in increments.PROOFS)
            cards.append(f'<article class="seal"><h3>nazo-state {version[1:]} · RFC 3161</h3><code>{seal}</code><p>{links}</p></article>')
    return "".join(cards)


def comparison(rows, folder):
    import json
    from statistics import geometric_mean
    modes = json.loads((folder/'fleet.json').read_bytes())
    previous,current = ('nazo023','nazo024') if 'nazo024' in modes else ('nazo022','nazo023')
    parts = [f"<h3>nazo-state · {modes[previous]['version'][1:]} → {modes[current]['version'][1:]}</h3>",
             '<div class="wrap"><table><thead><tr><th>', bi("模式","Mode"), '</th><th>',
             bi("场景","Cases"), '</th><th>', bi("吞吐量","Throughput"),
             '</th><th>P50</th><th>P99</th></tr></thead><tbody>']
    for mode in ('memory','everysec','always'):
        old,new = [({r['case']:r for r in rows if r['db']==db and r['status']=='measured'}
                    if mode=='memory' else modes[db]['modes'][mode]['cases'])
                   for db in (previous,current)]
        require(old.keys()==new.keys() and old,'mismatched release cases')
        label=bi("内存","Memory") if mode=='memory' else mode
        parts.append(f'<tr><th>{label}</th><td>{len(old)}</td>')
        for metric in ('ops_s','p50_us','p99_us'):
            change=geometric_mean(new[k][metric]/old[k][metric] for k in old)-1
            parts.append(f'<td>{change:+.2%}</td>')
        parts.append('</tr>')
    parts.extend(['</tbody></table></div><p>',bi(
        "逐项计算新版与旧版的比值，再取几何平均。吞吐量越高越好，延迟越低越好。两版 everysec 都使用 ack-after-write no。",
        "Each column shows the geometric mean of per-workload ratios, expressed as a change. Higher throughput and lower latency are better. Both everysec runs used ack-after-write no."),'</p>'])
    return ''.join(parts)
