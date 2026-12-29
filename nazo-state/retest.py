"""Compare signed releases on matching workloads without replacing earlier results."""
from html import escape
import shutil

import increments
from measure import require
from suite import digest


def bi(zh, en):
    return f'<span data-en="{escape(en)}">{escape(zh)}</span>'


RELEASES = {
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
