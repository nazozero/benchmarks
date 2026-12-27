"""Render the verified comparison and retain the pre-timestamp archive separately."""

import csv
import json
from collections import Counter
from html import escape

from measure import require


def read(path):
    with path.open(newline="", encoding="utf8") as f:
        return list(csv.reader(f))


def bi(zh, en):
    return f'<span data-en="{escape(en, quote=True)}">{escape(zh)}</span>'


def table(header, rows):
    return (
        '<div class="wrap"><table><thead><tr>'
        + "".join("<th>" + escape(x) + "</th>" for x in header)
        + "</tr></thead><tbody>"
        + "".join(
            "<tr><th>"
            + escape(row[0])
            + "</th>"
            + "".join(
                f'<td class="{escape(str(v), quote=True)}">{escape(str(v))}</td>'
                for v in row[1:]
            )
            + "</tr>"
            for row in rows
        )
        + "</tbody></table></div>"
    )


def display(name):
    product, _, version = name.partition(" ")
    labels = {
        "nazo": "nazo-state main",
        "redis": "Redis",
        "valkey": "Valkey",
        "dragonfly": "Dragonfly",
        "kividb": "KiviDB",
        "kevy": "Kevy",
        "keydb": "KeyDB",
        "garnet": "Garnet",
    }
    if product not in labels:
        return name
    return (
        labels[product] + " " + version.removeprefix("docker.io/valkey/valkey-bundle:")
    )


def matrix(public):
    header, *rows = read(public / "report/cases.csv")
    names = header[1:]
    statuses = ["PASS", "FAIL", "REJECTED", "ERROR", "UNSUPPORTED", "UNVERIFIED", "N/A"]
    require(
        header[0] == "case" and names and len(names) == len(set(names)) and rows,
        "comparison header",
    )
    require(
        len({r[0] for r in rows}) == len(rows)
        and all(len(r) == len(header) and set(r[1:]) <= set(statuses) for r in rows),
        "invalid statuses",
    )
    counts = []
    for i, name in enumerate(names, 1):
        source = read(public / "inputs" / str(i) / "report/cases.csv")
        require(
            source[0] == ["case", "status"]
            and sorted(source[1:]) == [[r[0], r[i]] for r in rows],
            "comparison differs from signed source",
        )
        totals = Counter(r[i] for r in rows)
        counts.append([display(name), *[totals[x] for x in statuses]])
    body = (public / "report/index.html").read_text()
    payload = json.loads(
        body.split('<script type="application/json" id="payload">', 1)[1].split(
            "</script>", 1
        )[0]
    )
    binaries = dict(payload["sections"][0][2])
    require(list(binaries) == names, "wrong binary ordering")
    return ["Case", *map(display, names)], rows, statuses, counts, binaries


def render(folder, checked):
    public = folder / "public"
    header, rows, statuses, counts, binaries = matrix(public)
    names = header[1:]
    recheck = ""
    if (folder / "supplement").exists():
        sub, checks, _, _, other = matrix(folder / "supplement")
        require(other.items() <= binaries.items(), "supplement binary mismatch")
        recheck = (
            "<h3>"
            + bi("独立复核 · TLS 与显式同步", "Separate checks · TLS and sync barriers")
            + "</h3><p>"
            + bi(
                "复核使用 OpenSSL 3.5.10，在 always 模式下增加显式同步。混合密钥组和独立密钥组分别验证。复核不替换主表。",
                "OpenSSL 3.5.10 and explicit sync in always mode. Hybrid and standalone groups are tested separately. The main table is unchanged.",
            )
            + ' <a href="supplement/evidence.html">'
            + bi("复核凭证", "Evidence")
            + "</a></p>"
            + table(sub, checks)
        )
    (folder / "matrix.json").write_text(json.dumps([header, *rows]))
    n, m = len(names), len(rows)
    home = folder.parent / "index.html"
    home.write_text(
        home.read_text()
        .replace(
            '<span class="state muted"><span data-en="Historical results">历史报告</span>',
            '<span class="state">' + bi("双时间戳已核验", "Verified timestamps"),
        )
        .replace(
            '<span data-en="8 services · 283 checks per service">8 个服务 · 每个服务 283 项检查</span>',
            bi(f"{n} 个服务 · 每个服务 {m} 项", f"{n} servers · {m} cases each"),
        )
        .replace('href="cases.csv"', 'href="correctness/public/report/cases.csv"')
    )
    page = folder / "index.html"
    html = page.read_text()
    a = html.index('<div class="crumb">')
    b = html.index("</div></div>", a)
    html = (
        html[:a]
        + f'<div class="crumb">RESP2 / RESP3 · {checked["result_utc"][:10]} UTC</div><h1>'
        + bi("正确性验证", "Correctness")
        + "</h1><p>"
        + bi(
            f"{n} 个服务 · 每个服务 {m} 项 · 共 {n * m:,} 个状态记录",
            f"{n} servers · {m} cases each · {n * m:,} status records",
        )
        + "</p>"
        + html[b:]
    )
    a = html.index('<aside class="archive">')
    b = html.index("</aside>", a) + 8
    html = html[:a] + html[b:]
    page.write_text(
        html.replace("a8b4a55d875de4e34d4dc567907c8fa01d7b87c2", "main").replace(
            'data-en="Follow-up">独立复核', 'data-en="Archive">历史报告'
        )
    )
    archive = folder / "additional.html"
    prior = [
        (folder / f"{k}.html").read_text().split(">", 1)[1].rsplit("</section>", 1)[0]
        for k in ("results", "additional", "notes", "methods")
    ]
    archive.write_text(
        '<section data-page="additional"><h2>'
        + bi("历史报告 · 未申请时间戳", "Archive · No timestamps")
        + '</h2><a download href="../cases.csv">CSV ↓</a>'
        + "".join(prior)
        + "</section>"
    )
    cases = folder / "cases.html"
    cases.write_text(
        cases.read_text()
        .replace("../cases.csv", "public/report/cases.csv")
        .replace('id="matrix"', 'id="matrix" data-verified')
    )
    (folder / "results.html").write_text(
        '<section data-page="results"><h2>'
        + bi("用例结果", "Case results")
        + "</h2><p>"
        + bi(
            "列出每项检查的状态。不支持、未验证和不适用分别计数。",
            "Unsupported, unverified and inapplicable cases are counted separately.",
        )
        + "</p>"
        + table(["Server", *statuses], counts)
        + recheck
        + "<h3>"
        + bi("重启后数据一致性", "Data consistency after restart")
        + "</h3>"
        + table(
            header,
            [
                r
                for r in rows
                if r[0].startswith(
                    ("storage.collections", "storage.basic-", "storage.crash-")
                )
            ],
        )
        + "</section>"
    )
    vectors = folder / "vectors.html"
    vectors.write_text(
        vectors.read_text().replace(
            "</h2>",
            "</h2>"
            + table(
                header,
                [
                    r
                    for r in rows
                    if r[0].startswith(
                        ("vector.", "storage.vector-", "extension.vector")
                    )
                ],
            ),
            1,
        )
    )
    methods = folder / "methods.html"
    html = methods.read_text()
    methods.write_text(
        html[: html.index("<h3>")]
        + "<p>"
        + bi(
            "各用例使用独立进程和临时目录，包含脚本命令。集合恢复用例在两次重启后分别核对二进制值、删除结果和同分排序。",
            "Each case uses isolated processes and temporary storage. Scripting is included. The collection test checks binary values, deletion and tie order after two restarts.",
        )
        + "</p>"
        + html[
            html.index('<h3><span data-en="Behavioral assertions">') : html.index(
                "</ul>"
            )
            + 5
        ]
        + "</section>"
    )
    (folder / "notes.html").write_text(
        '<section data-page="notes"><h2>'
        + bi("如何解读差异", "Reading differences")
        + "</h2><p>"
        + bi(
            "先选择接口和用例，再查看对应服务的状态。拒绝命令、超时或缺少同步屏障都不能单独证明数据损坏。进程恢复检查不模拟掉电。",
            "Compare the same API and case. Rejection, timeout or a missing sync barrier alone cannot establish corruption. Process recovery does not simulate power loss.",
        )
        + "</p><h3>"
        + bi("需要核对的用例", "Cases to review")
        + "</h3>"
        + table(header, [r for r in rows if {"FAIL", "ERROR"}.intersection(r[1:])])
        + "</section>"
    )
