"""Publish the isolated 0.2.0 measurements without replacing the original cohort."""
from html import escape
import shutil

import increments
from measure import require
from suite import digest


def bi(zh, en):
    return f'<span data-en="{escape(en)}">{escape(zh)}</span>'


def include(src, out, original, rows):
    dst = out / "retest"
    dst.mkdir()
    for name in increments.PROOFS:
        require(not (src / name).is_symlink(), "unexpected evidence link")
        shutil.copyfile(src / name, dst / name)
    plan, records = increments.verify_batch(dst)
    added = increments.merge(plan, records)
    engine = plan["engines"]["nazo"]
    require(
        list(plan["engines"]) == ["nazo"]
        and engine["version"] == "v0.2.0"
        and engine["sha256"] == "f4c87cde89c6b808262859bc5aad77a0879e83c7b90dbb1aea53eeb20a9c71a8"
        and plan["tool"]["fleet.py"] == "fc2a80645aae41fddb286502c97f6bc910abf40ea62ca1ae65cfde00eb8e3f80"
        and len(added) == 44,
        "unexpected retest plan",
    )
    require(digest(dst / "COMPLETE.json") == "0a5289fc9aa1458b631eb2a11ed3167c625d45345421aeb735c0713932102997",
            "unknown release evidence")
    require(original["engines"]["nazo"]["version"] == "v0.1.2"
            and all(original[k] == plan[k] for k in ("cases", "core_groups", "l3_domains", "controls"))
            and all(original["environment"][k] == plan["environment"][k]
                    for k in ("cpu", "server", "client", "physical", "kernel", "filesystem"))
            and all(original["fleet"][k] == plan["fleet"][k] for k in ("devices", "rust", "policy")),
            "incompatible version comparison")
    rows.extend(dict(row, db="nazo020") for row in added)
    return dict(baseline=plan["fleet"]["baseline"], modes=plan["_results"], stages=plan["_stages"])


def describe(resp):
    from pages import replace
    dst = resp / "retest"
    text = bi("两版 nazo-state 使用同规格独立实例、相同核数和负载。0.2.0 重新构建了客户端。everysec 对比统一使用 ack-after-write no，0.1.2 的 yes 主测保留在专项对照中。版本变化包含构建和环境差异。",
              "Both nazo-state versions used matching instances, CPU allocations and workloads. Clients were rebuilt for 0.2.0. Both everysec entries use ack-after-write no. The original 0.1.2 yes run remains in the ACK comparison. Changes include build and environment differences.")
    replace(resp / "methods.html", "</section>", "<p>" + text + "</p></section>")
    links = " · ".join(f'<a download href="retest/{name}">{name}</a>' for name in increments.PROOFS)
    return '<article class="seal"><h3>nazo-state 0.2.0 · RFC 3161</h3><code>' + digest(dst / "COMPLETE.json") + '</code><p>' + links + '</p></article>'
