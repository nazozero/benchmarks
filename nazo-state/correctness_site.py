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


def behavior(html, rows):
    start = html.index('<h3><span data-en="Behavioral assertions">')
    if not any(r[0].startswith("negative.") for r in rows):
        return html[start : html.index("</ul>", start) + 5]
    items = [
        (
            "负向检查使用预先列出的公开指令。参数缺失、错误类型、溢出和互斥选项须返回对应类别的错误。另一条连接检查原值、目标键和剩余 TTL，原连接随后执行 PING 和正常读写。只通过拒绝检查不能证明指令完整可用。",
            "Negative checks use a fixed list of public commands. Missing arguments, wrong types, overflow and conflicting options require specific error categories. A second connection checks values, destinations and remaining TTL. The original connection must still respond and accept valid writes. Rejection alone does not establish full support.",
        ),
        (
            "按单调时钟记录实际过期。要求到期前最后 25 ms 内仍有存活样本，最多允许提前 5 ms。超过截止时间 150 ms 仍能读到值判失败。因调度缺少关键采样时记为未验证。",
            "Expiry uses a monotonic clock. A live sample is required within the last 25 ms. Expiration more than 5 ms early or a value readable over 150 ms late fails. Missing critical samples are unverified.",
        ),
        (
            "阻塞命令依次请求 80、200、450 ms 超时。空回复允许提前 5 ms、推迟 250 ms，随后检查连接和新写入。另测等待者注册、唤醒次序与 300 秒慢订阅。",
            "Blocking requests use 80, 200 and 450 ms timeouts. Null replies allow 5 ms early and 250 ms late. The connection and subsequent writes are checked separately from waiter registration, wake order and the 300-second slow subscriber.",
        ),
        (
            "事务区分 WATCH 冲突、DISCARD、执行期单条失败和未提交时进程退出。连续 16 笔事务的两份写入和计数必须构成同一前缀。异步模式无同步确认时，合法短前缀记未验证。",
            "Transactions distinguish WATCH conflicts, DISCARD, individual execution errors and process death before EXEC. Two values and a counter must match one prefix of 16 transactions. An incomplete valid prefix without sync in asynchronous modes is unverified.",
        ),
        (
            "恢复检查在私有目录内终止服务进程，验证停机期间过期、原到期时间、删除和再次重启。需要同步保证的异步场景须有明确的同步确认。进程终止保留操作系统缓存，不能模拟物理掉电。",
            "Recovery checks kill a private server process and verify expiration during downtime, original deadlines, deletes and repeated restarts. Asynchronous cases requiring durability need an explicit sync acknowledgement. Process death preserves OS caches and does not simulate power loss.",
        ),
        (
            "TLS 1.3 分别验证 X25519 和 X25519MLKEM768 的协商、证书、二进制读写，以及错误主机名、不受信证书和明文连接的拒绝行为。",
            "TLS 1.3 checks X25519 and X25519MLKEM768 negotiation, certificates, binary I/O and rejection of hostname mismatch, untrusted certificates and plaintext.",
        ),
    ]
    return (
        html[start : html.index('<li><span lang="zh-CN"><b>阻塞', start)]
        + "".join("<li>" + bi(*item) + "</li>" for item in items)
        + "</ul>"
    )


def boundaries(folder, rows):
    groups = [
        ("negative.", "负向测试", "Negative cases"),
        ("negative.arity-", "参数数量", "Argument count"),
        ("negative.type-", "错误类型", "Wrong type"),
        (
            "blocking. concurrent. command.expiry command.h-expiry command.s-expiry negative.expiry- negative.watch-",
            "时序与并发",
            "Timing and concurrency",
        ),
        ("storage.", "持久化与恢复", "Persistence and recovery"),
        ("storage.crash-", "进程崩溃", "Process crashes"),
        (
            "storage.fault- storage.torn-tail",
            "写入故障和日志截断",
            "Write faults and truncated logs",
        ),
    ]

    def count(group):
        return sum(r[0].startswith(tuple(group.split())) for r in rows)

    if not count("negative."):
        return
    index = folder / "index.html"
    index.write_text(
        index.read_text().replace(
            '<a href="#cases">',
            '<a href="#negative">'
            + bi("边界与恢复", "Boundaries and recovery")
            + '</a><a href="#cases">',
            1,
        )
    )
    cards = []
    for i, zh, en in [
        (
            0,
            "检查拒绝原因、异常后的数据和连接复用。参数数量与错类型分别列出。",
            "Checks rejection reasons, state and connection reuse. Arity and wrong type have separate filters.",
        ),
        (
            3,
            "核对过期前后读数、阻塞超时、唤醒顺序与并发历史。",
            "Checks reads around expiry, blocking deadlines, wake order and concurrent histories.",
        ),
        (
            4,
            "核对事务原子性、离线过期、重启后再写入和故障恢复。",
            "Checks transaction atomicity, offline expiry, writes after restart and fault recovery.",
        ),
    ]:
        group, title, label = groups[i]
        cards.append(
            "<article><small>"
            + bi(title, label)
            + "</small><h3>"
            + bi(f"{count(group)} 项", f"{count(group)} cases")
            + "</h3><p>"
            + bi(zh, en)
            + "</p></article>"
        )
    specific = [r[0] for r in rows if r[0].startswith("negative.")
                and not r[0].startswith(("negative.arity-", "negative.type-"))]
    if specific:
        groups.insert(1, (" ".join(specific), "参数边界与状态", "Values and state"))
    options = "".join(
        f'<option value="{key}" data-en="{en}">{zh}</option>'
        for key, zh, en in groups
        if count(key)
    )
    cases = (folder / "cases.html").read_text()
    controls = cases[cases.index('<div class="filter">') :].replace(
        '<input type="search"', '<label>' + bi("检查类别", "Case group")
        + ' <select id="family">' + options + '</select></label><input type="search"', 1
    )
    (folder / "negative.html").write_text(
        '<section data-page="negative"><h2>'
        + bi("边界与恢复", "Boundaries and recovery")
        + '</h2><div class="steps">'
        + "".join(cards)
        + "</div><p>"
        + bi(
            "各分类可能重叠。先选类别，再按用例名、服务和状态筛选。每格与逐项对照使用同一份核验数据。",
            "Categories may overlap. Choose a group, then filter by case, server and status. Each cell uses the same verified matrix.",
        )
        + "</p>"
        + controls
    )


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
    for suffix, pin in (("023","5cd100c4cae4e8c3cabb35fe911259fdeb102fb2487aab45188ef4f90775dce5"),
                        ("024","10fdeede7db86ea214b0f66f737cd1ca0a21c52578d4e849f7de655691bfff19")):
        release = folder / ("retest"+suffix)
        if not release.exists():
            continue
        import publication
        from suite import digest
        checked = publication.verify(release)
        require(digest(release / "COMPLETE.json") == pin,
                "unrecognized correctness release")
        columns, *cases = read(release / "report/cases.csv")
        values = dict(cases)
        require(columns == ["case", "status"] and len(values) == len(cases) == len(rows)
                and set(values) == {r[0] for r in rows} and set(values.values()) <= set(statuses),
                "mismatched release cases")
        label = "nazo-state " + ".".join(suffix)
        header.append(label)
        names.append(label)
        for row in rows:
            row.append(values[row[0]])
        totals = Counter(values.values())
        counts.append([label, *[totals[x] for x in statuses]])
        links = f'<p>{label} · <a href="{release.name}/evidence.html">' + bi("时间戳凭证", "Timestamp evidence") + f'</a> · <a download href="{release.name}/report/cases.csv">CSV ↓</a></p>'
        recheck = links + recheck
        trust = folder / "trust.html"
        trust.write_text(trust.read_text().replace("</section>", links + "</section>", 1))
        with (folder / "combined.csv").open("w", newline="", encoding="utf8") as f:
            csv.writer(f).writerows([header, *rows])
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
            bi(f"{n} 个版本 · 每个版本 {m} 项", f"{n} versions · {m} cases each"),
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
            f"{n} 个版本 · 每个版本 {m} 项 · 共 {n * m:,} 个状态记录",
            f"{n} versions · {m} cases each · {n * m:,} status records",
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
    if release.exists():
        for file in (home, cases, page):
            file.write_text(file.read_text().replace("public/report/cases.csv", "combined.csv"))
    boundaries(folder, rows)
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
        + behavior(html, rows)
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
